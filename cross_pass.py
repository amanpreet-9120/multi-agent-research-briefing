#!/usr/bin/env python3
"""Cross-document pass over the newest per-document run (runs/*-docpass.json).

Usage: python3 cross_pass.py [--as-of YYYY-MM-DD]

Never reads library/. Steps:
  1. Number every finding F001, F002, ... in a stable order (file name, then the order in that file).
  2. In code, reusing coordinator.py: conflicts, gaps, period differences, freshness.
  3. One `claude -p` call gets ONLY the numbered findings and returns relationship issues that
     code cannot decide (guarantee vs performance, contradicted claims, target-only, date issues).
  4. Code check: every cited id exists, and every number in an explanation appears in the cited
     findings' value, evidence or period_covered. Issues that fail are marked unverified.
  5. Save runs/<timestamp>-cross.json and print the issues with their finding ids.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import coordinator
import helper

ISSUE_TYPES = ["guarantee_vs_performance", "claim_contradicted", "target_only", "date_inconsistency"]

ISSUE_SCHEMA = {
    "type": "object",
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ISSUE_TYPES},
                    "carriers": {"type": "array", "items": {"type": "string"}},
                    "finding_ids": {"type": "array", "items": {"type": "string"}},
                    "explanation": {"type": "string"},
                },
                "required": ["type", "carriers", "finding_ids", "explanation"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["issues"],
    "additionalProperties": False,
}

PROMPT = """You are checking relationships between findings about freight carriers.
You receive ONLY the numbered findings below (JSON, one per line). You have no other information.

Report relationship issues of these types:
- guarantee_vs_performance: a carrier's on-time performance compared with ITS OWN on-time guarantee
  (say whether the performance is below, meets or exceeds the guarantee).
- claim_contradicted: a marketing claim contradicted by the same carrier's own performance or contract findings.
- target_only: a carrier whose on-time commitment is only a target with no guarantee or remedy.
- date_inconsistency: for EACH carrier, check whether the period a performance report covers starts
  before that carrier's contract effective date. If it does, report it.

Rules:
1. Use only the findings given. No general knowledge, industry norms or assumptions.
2. Every figure, percentage or date in an explanation must be copied from a finding you cite in
   finding_ids. Write periods and dates exactly as they appear in the findings (e.g. "Q1 2026",
   "2026-03-05"); do not compute or write new dates.
3. Compare a carrier's performance with ITS OWN guarantee only, never with another carrier's.
4. If a relationship cannot be established from the findings, do not report it.
5. finding_ids lists every finding the issue relies on, by id (e.g. "F012").
6. Keep each explanation short and plain.

FINDINGS:
{findings}
"""

NUMBER = re.compile(r"\d{4}-\d{2}-\d{2}|\d+(?:\.\d+)?")


def newest_docpass():
    files = sorted(helper.RUNS.glob("*-docpass.json"))
    if not files:
        sys.exit("No runs/*-docpass.json found; run doc_pass.py first")
    return files[-1]


def number_findings(docpass):
    """Stable ids: documents in file-name order, findings in the order the pass returned them."""
    numbered, n = [], 0
    for file_name in sorted(docpass["documents"]):
        carrier = file_name.split("_", 1)[0]
        for f in docpass["documents"][file_name]["findings"]:
            n += 1
            numbered.append({"id": f"F{n:03d}", "carrier": carrier, **f})
    return numbered


def code_step(numbered, as_of):
    """Conflicts, gaps, period differences and freshness, using coordinator's functions."""
    results = []
    for carrier in helper.CARRIERS:
        fs = [f for f in numbered if f["carrier"] == carrier]
        results.append((carrier, {"run_file": "docpass", "findings": fs, "warnings": []}, None))
    merged = coordinator.merge(results)
    coordinator.add_freshness(merged, as_of)

    def ids_for(carrier, topic, value, source):
        return [f["id"] for f in numbered if f["carrier"] == carrier and f["topic"] == topic
                and f["value"] == value and f["source_file"] == source]

    conflicts = []
    for c in merged["conflicts_detected"]:
        conflicts.append({**c, "values": [{**v, "ids": ids_for(c["carrier"], c["topic"], v["value"], v["source_file"])}
                                          for v in c["values"]]})

    gaps = []
    for topic in helper.TOPICS:
        for carrier in helper.CARRIERS:
            if not any(f["carrier"] == carrier and f["topic"] == topic and f.get("value") is not None
                       for f in numbered):
                gaps.append({"carrier": carrier, "topic": topic})

    freshness = {f_id: None for f_id in (f["id"] for f in numbered)}
    for per_carrier in merged["findings_by_topic"].values():
        for entries in per_carrier.values():
            for e in entries:
                freshness[e["id"]] = {"age_days": e["age_days"], "freshness": e["freshness"]}

    stale = [{**s, "ids": ids_for(s["carrier"], s["topic"], s["value"], s["source_file"])}
             for s in merged["stale_findings"]]
    undated = [{**u, "ids": ids_for(u["carrier"], u["topic"], u["value"], u["source_file"])}
               for u in merged["undated_findings"]]
    return {
        "as_of": merged["as_of"],
        "conflicts": conflicts,
        "gaps": gaps,
        "period_differences": merged["comparability"],
        "stale_findings": stale,
        "undated_findings": undated,
        "freshness_by_id": freshness,
    }


def model_step(numbered):
    lines = "\n".join(json.dumps({k: f.get(k) for k in ("id", "carrier", "topic", "value", "evidence",
                                                        "source_file", "document_date", "period_covered")})
                      for f in numbered)
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    cmd = ["claude", "-p", "--tools", "", "--output-format", "json", "--json-schema", json.dumps(ISSUE_SCHEMA)]
    started = time.monotonic()
    proc = subprocess.run(cmd, input=PROMPT.format(findings=lines), capture_output=True, text=True,
                          env=env, timeout=900)
    wall = round(time.monotonic() - started, 1)
    if proc.returncode != 0:
        sys.exit(f"claude failed ({proc.returncode}):\n{proc.stderr or proc.stdout}")
    result = json.loads(proc.stdout)
    structured = result.get("structured_output")
    if not structured:
        sys.exit(f"No structured_output in response:\n{proc.stdout[:2000]}")
    return structured["issues"], {**helper._meta(result), "wall_seconds": wall}


def guarantee_date_overlaps(issues):
    """Carriers with both a guarantee_vs_performance and a date_inconsistency issue (decided in code)."""
    def carriers(kind):
        return {c.lower() for i in issues if i["type"] == kind for c in i["carriers"]}
    return sorted(carriers("guarantee_vs_performance") & carriers("date_inconsistency"))


def check_issue(issue, by_id):
    """Every id exists; every number in the explanation appears in a cited finding's value, evidence
    or period_covered."""
    problems = []
    missing = [i for i in issue["finding_ids"] if i not in by_id]
    if missing:
        problems.append(f"unknown finding ids {missing}")
    if not issue["finding_ids"]:
        problems.append("no finding ids cited")
    cited_numbers = set()
    for i in issue["finding_ids"]:
        if i in by_id:
            f = by_id[i]
            # period_covered is included: it is part of the cited finding and was code-checked
            # against the source file by doc_pass.py. document_date is not (never code-checked).
            for field in ("value", "evidence", "period_covered"):
                cited_numbers |= set(NUMBER.findall(str(f.get(field) or "").replace(",", "")))
    used = NUMBER.findall(issue["explanation"].replace(",", ""))
    unsupported = sorted({u for u in used if u not in cited_numbers})
    if unsupported:
        problems.append(f"numbers not in cited findings: {unsupported}")
    return problems


def run(as_of, dp_path=None):
    """Cross pass over a doc-pass run (default: newest). Saves runs/<ts>-cross.json; returns (record, path)."""
    dp_path = Path(dp_path) if dp_path else newest_docpass()
    numbered = number_findings(json.loads(dp_path.read_text()))
    by_id = {f["id"]: f for f in numbered}
    code = code_step(numbered, as_of)

    issues, meta = model_step(numbered)
    for issue in issues:
        problems = check_issue(issue, by_id)
        issue["verified"] = not problems
        issue["problems"] = problems

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = helper.RUNS / f"{stamp}-cross.json"
    record = {
        "timestamp": stamp,
        "docpass_run": dp_path.name,
        "numbered_findings": numbered,
        "code_results": code,
        "model_issues": issues,
        "guarantee_date_overlaps": guarantee_date_overlaps(issues),
        "model_call": meta,
    }
    out.write_text(json.dumps(record, indent=2))
    return record, out


def main():
    parser = argparse.ArgumentParser(description="Cross-document pass over the newest doc-pass run")
    parser.add_argument("--as-of", default=coordinator.DEFAULT_AS_OF, help="YYYY-MM-DD for freshness")
    args = parser.parse_args()
    try:
        as_of = coordinator.parse_as_of(args.as_of)
    except ValueError as e:
        parser.error(f"--as-of: {e}")

    record, out = run(as_of)
    dp_path, numbered, code = Path(record["docpass_run"]), record["numbered_findings"], record["code_results"]
    issues, meta = record["model_issues"], record["model_call"]

    print(f"Doc pass: {dp_path.name}   findings numbered: F001-F{len(numbered):03d}")
    print(f"\nCODE: conflicts ({len(code['conflicts'])})")
    for c in code["conflicts"]:
        vals = "; ".join(f"{v['value']} [{v['source_file']}] {','.join(v['ids'])}" for v in c["values"])
        print(f"  - {c['carrier']} / {c['topic']}: {vals}")
    print(f"CODE: gaps ({len(code['gaps'])})")
    for g in code["gaps"]:
        print(f"  - {g['carrier']} / {g['topic']}: no finding")
    print(f"CODE: period differences ({len(code['period_differences'])})")
    for e in code["period_differences"]:
        who = "; ".join(f"{c['carrier']} {c['period_covered'] or 'no period'} [{c['source_file']}]" for c in e["carriers"])
        print(f"  - {e['topic']}: {e['reason']}: {who}")
    print(f"CODE: freshness as of {code['as_of']}: {len(code['stale_findings'])} stale "
          f"({', '.join(i for s in code['stale_findings'] for i in s['ids'])}), "
          f"{len(code['undated_findings'])} undated")

    print(f"\nMODEL: relationship issues ({len(issues)})")
    for k, issue in enumerate(issues, 1):
        tag = "verified" if issue["verified"] else "UNVERIFIED: " + "; ".join(issue["problems"])
        print(f"  {k}. [{issue['type']}] {', '.join(issue['carriers'])}  ids: {', '.join(issue['finding_ids'])}  ({tag})")
        print(f"     {issue['explanation']}")
    print(f"\nModel call: ${meta['cost_usd']:.4f}, {meta['seconds']}s (wall {meta['wall_seconds']}s), "
          f"{meta['turns']} turn(s)")
    print(f"Saved {out.relative_to(helper.ROOT)}")


if __name__ == "__main__":
    main()
