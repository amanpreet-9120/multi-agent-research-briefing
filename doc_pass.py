#!/usr/bin/env python3
"""Per-document pass: one `claude -p` call per carrier document in library/, run in parallel.

Usage: python3 doc_pass.py

Each call sees exactly ONE document. Settings match helper.py file mode. The rule text is
reused from helper.py (helper.RULES), not copied. Topics a document does not cover produce no
finding at all: gaps are found later by code, not by this pass.
"""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import helper

CARRIERS = helper.CARRIERS
DOC_TYPES = ("rates", "contract", "performance", "brochure")

HEADER = """You are a research assistant extracting facts from ONE freight carrier document.
You know NOTHING except the document below, which is marked with its file name.
You are shown ONE document. Do not compare it with any other document and do not mention any other carrier or document.
"""

# Doc-pass-only rule; everything else comes from helper.RULES.
ONLY_THIS_DOCUMENT = """Return findings ONLY for topics this document states. For a topic this document does not
   cover, return NOTHING: no finding with a null value. Gaps are found later, not by you."""

DOC_RULES = [
    helper.RULES["only_stated"],
    ONLY_THIS_DOCUMENT,
    helper.RULES["one_per_claim"],
    helper.RULES["term_and_remedy"],
    helper.RULES["claim_figure_under_topic"],
    helper.RULES["period_not_issue_date"],
    helper.RULES["period_only_perf"],
    helper.RULES["document_date_separate"],
    helper.RULES["effective_date_contract_only"],
]


def library_documents():
    """The 10 carrier documents only: <carrier>_<type>.txt in library/."""
    docs = {}
    for p in sorted(helper.LIBRARY.iterdir()):
        carrier, _, doc_type = p.stem.partition("_")
        if p.is_file() and p.suffix == ".txt" and carrier in CARRIERS and doc_type in DOC_TYPES:
            docs[p.name] = p.read_text(encoding="utf-8")
    return docs


def build_prompt(name, text):
    topics = "\n".join(f"- {t}" for t in helper.TOPICS)
    rules = "\n".join(f"{i}. {r}" for i, r in enumerate(DOC_RULES, 1))
    return (HEADER + f"\nTopics to look for:\n{topics}\n\n" + helper.FIELDS + "\nRules:\n" + rules + "\n"
            + f'\nDOCUMENT:\n<document file="{name}">\n{text}\n</document>\n')


def run_one(item):
    name, text = item
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    cmd = ["claude", "-p", "--tools", "", "--output-format", "json", "--json-schema", json.dumps(helper.SCHEMA)]
    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, input=build_prompt(name, text), capture_output=True, text=True,
                              env=env, timeout=600)
        result = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        return name, {"error": f"{type(e).__name__}: {e}", "findings": [], "warnings": [],
                      "cost_usd": None, "seconds": round(time.monotonic() - started, 1)}
    structured = result.get("structured_output")
    if proc.returncode != 0 or not structured:
        return name, {"error": f"claude exit {proc.returncode}: {(proc.stderr or proc.stdout)[:300]}",
                      "findings": [], "warnings": [], "cost_usd": result.get("total_cost_usd"),
                      "seconds": round(time.monotonic() - started, 1)}
    raw = structured["findings"]
    # The pass must not return gaps; any null-value finding is dropped here and counted.
    findings = [f for f in raw if f.get("value") is not None]
    dropped = len(raw) - len(findings)
    # Same two code checks as helper.py: evidence verbatim, period_covered present in the source.
    warnings = helper.verify(findings, {name: text})
    meta = helper._meta(result)
    return name, {"findings": findings, "warnings": warnings, "dropped_null_findings": dropped, **meta}


def print_table(findings):
    rows = [(f["topic"], str(f["value"]), str(f.get("period_covered"))) for f in findings]
    headers = ("topic", "value", "period_covered")
    if not rows:
        print("  (no findings)")
        return
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    print("  " + "  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("  " + "-" * (sum(widths) + 2 * (len(widths) - 1)))
    for r in rows:
        print("  " + "  ".join(c.ljust(w) for c, w in zip(r, widths)))


def run():
    """Run the per-document pass, save runs/<ts>-docpass.json, return (record, path)."""
    docs = library_documents()
    if len(docs) != 10:
        print(f"note: expected 10 carrier documents, found {len(docs)}", file=sys.stderr)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(docs)) as pool:
        results = dict(pool.map(run_one, docs.items()))
    wall = round(time.monotonic() - start, 1)

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    total_cost = sum(r.get("cost_usd") or 0 for r in results.values())
    record = {
        "timestamp": stamp,
        "documents": results,
        "total_cost_usd": round(total_cost, 4),
        "sum_call_seconds": round(sum(r.get("seconds") or 0 for r in results.values()), 1),
        "wall_seconds": wall,
    }
    helper.RUNS.mkdir(exist_ok=True)
    out = helper.RUNS / f"{stamp}-docpass.json"
    out.write_text(json.dumps(record, indent=2))
    return record, out


def main():
    record, out = run()
    results = record["documents"]
    docs = list(results)
    total_cost, wall = record["total_cost_usd"], record["wall_seconds"]
    for name in docs:
        r = results[name]
        cost = f"${r['cost_usd']:.4f}" if r.get("cost_usd") is not None else "n/a"
        print(f"=== {name}  ({len(r['findings'])} findings, {cost}, {r.get('seconds')}s)")
        if r.get("error"):
            print(f"  ERROR: {r['error']}")
        print_table(r["findings"])
        if r.get("dropped_null_findings"):
            print(f"  note: dropped {r['dropped_null_findings']} null-value finding(s) the model returned")
        for w in r["warnings"]:
            print(f"  WARNING: {w}")
        print()

    print("Totals per document:")
    for name in docs:
        print(f"  {name:<26} {len(results[name]['findings']):>3} findings   warnings: {len(results[name]['warnings'])}")
    n = sum(len(r["findings"]) for r in results.values())
    w = sum(len(r["warnings"]) for r in results.values())
    print(f"  {'TOTAL':<26} {n:>3} findings   warnings: {w}")
    print(f"Cost: ${total_cost:.4f}   wall time: {wall}s   sum of call times: {record['sum_call_seconds']}s")
    print(f"Saved {out.relative_to(helper.ROOT)}")
    sys.exit(1 if any(r.get("error") for r in results.values()) else 0)


if __name__ == "__main__":
    main()
