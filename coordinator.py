#!/usr/bin/env python3
"""Coordinator: runs helper.py for every carrier in parallel, merges the findings
in code, then makes ONE `claude -p` call to write a comparison briefing.

Usage: python3 coordinator.py [--as-of YYYY-MM-DD] [--passes]   (default as-of date: 2026-04-15)

Default mode: one helper per carrier, merged in code, one writer call.
--passes mode: per-document pass (doc_pass.py), cross-document pass (cross_pass.py), the same
merge/comparability/freshness in code, then one writer call that also lists the cross-pass
relationship issues.

The writer model sees only the merged findings, never the raw documents.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
HELPER = ROOT / "helper.py"
CARRIERS = ("northline", "redcliff", "seaway")

WRITER_INSTRUCTIONS = """You are writing a carrier comparison briefing for a logistics buyer.
You receive ONLY the merged findings below (JSON). You have no other information.

Write the briefing in plain English, in Markdown, with exactly these sections in this order:
## Summary
## Comparison table
## Conflicts
## Not found
## Things that cannot be compared
## Stale or undated figures
## Claims without support

Rules:
1. Use only the findings given. Do not use industry norms, general knowledge, or assumptions.
2. Never use one carrier's figures to fill in or judge another carrier.
3. Every figure you write must name its source file in brackets, e.g. "$1.95 per mile [redcliff_rates.txt]".
   When a document_date is given, you may add it; when it is null, say the document is undated.
4. Where a value is null or a carrier has no finding for a topic, write "not found in the documents".
5. The Conflicts section lists exactly the entries in "conflicts_detected", no more and no fewer.
   Give each one its own sub-heading in the form "### <Carrier>: <topic>", then show all its values
   side by side with their sources. Do not pick one or say which is correct. If conflicts_detected
   is empty, write "No conflicts found." Findings from the same source file are never a conflict.
6. Compare a carrier's on-time performance with its OWN on-time guarantee only where both exist for
   that carrier. Note if the performance period and the guarantee's measurement period differ.
7. "Things that cannot be compared": figures that look alike but are measured differently
   (different periods, units, bases, or a target versus a guarantee). Explain why, citing sources.
8. "Claims without support": marketing claims or statements that are not backed by a figure in a
   dated performance or contract document, or that contradict one. Cite both sides.
9. If any carrier is listed under failed_carriers, say clearly in the Summary and in Not found that
   its findings are missing and why. Do not hide or skip it.
10. Findings marked "verified": false had evidence that could not be matched to the source file;
    flag any such figure as unverified wherever you use it.
11. "comparability" is a list worked out in code. Under "Things that cannot be compared", list EVERY
    comparability entry, one item each, giving its topic, its reason, and each carrier with its
    period_covered and source_file exactly as in the list (write "no period stated" for a null period).
    Do not drop, merge or reword these entries. Keep the rest of that section's content as well.
12. Freshness is worked out in code (as_of, age_days, freshness on every finding). The Comparison
    table must have a "Freshness" column. Lay it out with one row per figure, with these columns:
    Topic | Carrier | Value [source file] | Freshness. In the Freshness column, write that finding's
    freshness label exactly as given, followed by its document date in brackets, e.g. "current (2026-03-01)".
    For an undated finding, write "age unknown (undated)". Marketing claims may be one row per carrier.
13. "Stale or undated figures" lists EXACTLY the entries in "stale_findings" and "undated_findings",
    no others. For each, give the topic, carrier, value and source file, plus the document date and
    age in days (stale) or "undated". Add no extra judgement or commentary in that section.

MERGED FINDINGS:
{merged}
"""


def run_helper(carrier):
    """Run helper.py for one carrier. Returns (carrier, findings | None, error | None)."""
    try:
        proc = subprocess.run(
            [sys.executable, str(HELPER), carrier],
            capture_output=True, text=True, cwd=ROOT, timeout=900,
        )
    except subprocess.TimeoutExpired:
        return carrier, None, "helper timed out"
    if proc.returncode != 0:
        return carrier, None, f"helper exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:500]}"
    saved = [l[len("Saved "):].strip() for l in proc.stdout.splitlines() if l.startswith("Saved ")]
    if not saved:
        return carrier, None, "helper did not report a saved run file"
    try:
        data = json.loads((ROOT / saved[-1]).read_text())
    except (OSError, json.JSONDecodeError) as e:
        return carrier, None, f"could not read helper run file: {e}"
    findings = data.get("findings") or []
    if not findings:
        return carrier, None, "helper returned no findings"
    return carrier, {"run_file": saved[-1], "findings": findings, "warnings": data.get("warnings", [])}, None


# Topics whose values may be compared across document kinds: fuel surcharge (rate sheet against
# contract) and on-time performance (brochure claim against performance report).
CROSS_TYPE_TOPICS = {"fuel surcharge", "on-time performance"}
# Kinds that are never compared with each other, even under a cross-type topic.
NEVER_COMPARED = {"contract", "performance"}


DOC_KINDS = ("rates", "contract", "performance", "brochure")


def doc_kind(source_file):
    """Kind of document from its file name: the first known kind word after the carrier name,
    so seaway_performance.txt and seaway_performance_q1.txt are both "performance"."""
    parts = (source_file or "").rsplit(".", 1)[0].split("_")
    return next((p for p in parts[1:] if p in DOC_KINDS), "_".join(parts[1:]) or parts[0])


def merge(results):
    """Group findings by topic, then by carrier. Conflicting values stay side by side."""
    by_topic = {}
    carriers_ok, failed, run_files, warnings = [], {}, {}, {}
    for carrier, payload, error in results:
        if error:
            failed[carrier] = error
            continue
        carriers_ok.append(carrier)
        run_files[carrier] = payload["run_file"]
        if payload["warnings"]:
            warnings[carrier] = payload["warnings"]
        for f in payload["findings"]:
            entry = {
                "value": f.get("value"),
                "evidence": f.get("evidence"),
                "source_file": f.get("source_file"),
                "document_date": f.get("document_date"),
                "period_covered": f.get("period_covered"),
                "verified": f.get("verified"),
                **({"id": f["id"]} if "id" in f else {}),  # carried through for cross_pass.py
            }
            by_topic.setdefault(f["topic"], {}).setdefault(carrier, []).append(entry)

    # Every successful carrier appears under every topic; absent = empty list (not found).
    for topic in by_topic.values():
        for c in carriers_ok:
            topic.setdefault(c, [])

    # Flag a conflict only when one carrier has different values for the same topic coming from
    # DIFFERENT source files of the SAME kind of document (rates, contract, performance, brochure).
    # A contract clause is never compared with a performance report under one topic. Only the topics
    # in CROSS_TYPE_TOPICS may be compared across document kinds. Findings from one file are one statement.
    conflicts = []
    for topic, per_carrier in by_topic.items():
        if topic == "marketing claims":
            continue
        for c, entries in per_carrier.items():
            stated = [e for e in entries if e["value"] is not None]
            if topic in CROSS_TYPE_TOPICS:
                kinds = {doc_kind(e["source_file"]) for e in stated}
                if NEVER_COMPARED <= kinds:
                    # Compare everything except contracts, and everything except performance reports,
                    # so a contract clause and a performance report never meet in one comparison.
                    groups = [[e for e in stated if doc_kind(e["source_file"]) != k] for k in sorted(NEVER_COMPARED)]
                else:
                    groups = [stated]
            else:
                by_kind = {}
                for e in stated:
                    by_kind.setdefault(doc_kind(e["source_file"]), []).append(e)
                groups = list(by_kind.values())
            for group in groups:
                if len({e["source_file"] for e in group}) > 1 and len({e["value"] for e in group}) > 1:
                    conflicts.append({
                        "topic": topic,
                        "carrier": c,
                        "values": [{"value": e["value"], "source_file": e["source_file"],
                                    "document_date": e["document_date"]} for e in group],
                    })

    merged = {
        "carriers_requested": list(CARRIERS),
        "carriers_succeeded": carriers_ok,
        "failed_carriers": failed,
        "helper_run_files": run_files,
        "verification_warnings": warnings,
        "conflicts_detected": conflicts,
        "findings_by_topic": by_topic,
    }
    merged["comparability"] = comparability(merged)
    return merged


PERIOD_TOPICS = ("on-time performance", "damage rate")


def comparability(merged):
    """Decide in code which performance figures cannot be compared across carriers.

    For each PERIOD_TOPIC:
      * figures with period_covered null (e.g. a brochure claim) -> "no period stated", never compared;
      * carriers that succeeded but have no performance-document figure -> "no performance finding";
      * if the performance-document periods are not all the same -> one "periods differ" entry.
    Failed carriers are left out here; they are reported under failed_carriers.
    """
    entries = []
    by_topic = merged["findings_by_topic"]
    for topic in PERIOD_TOPICS:
        per_carrier = by_topic.get(topic, {})
        compared, missing = [], []
        for carrier in merged["carriers_succeeded"]:
            stated = [e for e in per_carrier.get(carrier, []) if e.get("value") is not None]
            for e in stated:
                if e.get("period_covered") is None:
                    entries.append({
                        "topic": topic,
                        "reason": "no period stated",
                        "carriers": [{"carrier": carrier, "value": e["value"], "period_covered": None,
                                      "source_file": e.get("source_file")}],
                    })
            perf = [e for e in stated if (e.get("source_file") or "").endswith("_performance.txt")
                    and e.get("period_covered") is not None]
            if not perf:
                missing.append(carrier)
            compared += [{"carrier": carrier, "value": e["value"], "period_covered": e["period_covered"],
                          "source_file": e["source_file"]} for e in perf]
        if missing:
            entries.append({
                "topic": topic,
                "reason": "no performance finding",
                "carriers": [{"carrier": c, "value": None, "period_covered": None, "source_file": None}
                             for c in missing],
            })
        if len({c["period_covered"] for c in compared}) > 1:
            entries.append({"topic": topic, "reason": "periods differ", "carriers": compared})
    return entries


DEFAULT_AS_OF = "2026-04-15"  # briefing preparation date; the library is fictional (newest doc 2026-04-08)


def parse_as_of(text):
    """Parse a YYYY-MM-DD date. Raises ValueError with a clear message on a bad format."""
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"invalid date {text!r}: use the format YYYY-MM-DD, e.g. 2026-04-15") from None


def freshness_label(age_days):
    if age_days is None:
        return "age unknown (undated)"
    if age_days <= 90:
        return "current"  # 0 to 90 days (a document dated after as-of counts as current, age < 0)
    if age_days <= 180:
        return "ageing"
    return "stale"


def add_freshness(merged, as_of):
    """Put age_days and freshness on every finding; build stale_findings and undated_findings."""
    merged["as_of"] = as_of.isoformat()
    stale, undated = [], []
    for topic, per_carrier in merged["findings_by_topic"].items():
        for carrier, entries in per_carrier.items():
            for e in entries:
                doc_date = e.get("document_date")
                if doc_date is None:
                    e["age_days"], e["freshness"] = None, freshness_label(None)
                else:
                    try:
                        e["age_days"] = (as_of - parse_as_of(doc_date)).days
                        e["freshness"] = freshness_label(e["age_days"])
                    except ValueError:
                        e["age_days"], e["freshness"] = None, f"age unknown (unreadable date {doc_date!r})"
                if e.get("value") is None:
                    continue  # a gap ("not found") is not a figure
                row = {"topic": topic, "carrier": carrier, "value": e["value"],
                       "source_file": e.get("source_file"), "document_date": doc_date,
                       "age_days": e["age_days"]}
                if e["freshness"] == "stale":
                    stale.append(row)
                elif doc_date is None:
                    undated.append(row)
    merged["stale_findings"] = stale
    merged["undated_findings"] = undated
    return merged


PASSES_INSTRUCTIONS = WRITER_INSTRUCTIONS.replace(
    "## Summary\n", "## Coverage and limits\n## Summary\n", 1
).replace(
    "## Claims without support\n", "## Claims without support\n## Relationships between documents\n", 1
).replace(
    "\nMERGED FINDINGS:", """14. "Relationships between documents" lists EXACTLY the entries in "relationships", no others and
    no more. For each, give its type, carriers and explanation, and its finding ids each with the
    source file shown in "resolved_findings" (e.g. "F042 [seaway_performance.txt]"). Mark any entry
    with "verified": false as unverified. Do not add relationships of your own in that section.
15. For every carrier listed in "guarantee_date_overlaps" (worked out in code: the carrier has both a
    guarantee_vs_performance and a date_inconsistency relationship), keep BOTH relationships and say
    that the guarantee may not cover the whole quarter, because the performance period starts before
    the contract took effect.
16. "coverage" is worked out in code and decides what was and was not read. "Coverage and limits" is
    the FIRST section. If coverage.failed_documents is empty, that section contains exactly the
    sentence "All {documents_total} documents were read." and nothing else. Otherwise it lists EXACTLY
    coverage.failed_documents (file, category, attempts, message) and EXACTLY
    coverage.incomplete_comparisons (their "reason" text), no others.
17. For every entry in coverage.could_not_be_checked, wherever that carrier's topic appears (the
    comparison table, Not found and elsewhere), write exactly "could not be checked: <file> failed"
    using its failed file(s). NEVER write "not found in the documents" for those entries. Use
    "not found in the documents" only for entries in coverage.not_found.
18. Never state, estimate or imply any figure or term from a failed document. A failed document
    supplied no findings; do not fill its topics from other carriers or from general knowledge.
19. For every coverage.incomplete_comparisons entry of comparison "conflict check", do not list a
    conflict for that carrier and topic; say under Conflicts that the check is incomplete and why, as a
    plain sentence after the conflict entries. Never give it a "###" heading: "###" headings under
    Conflicts are only for entries in conflicts_detected.
20. If any document failed, the Summary must include one sentence saying the briefing is partial and
    naming each failed document by file name.
21. For every entry in coverage.unconfirmed_figures, wherever that carrier's topic value appears (the
    Summary, the comparison table and elsewhere), write the value followed by
    "(unconfirmed: <failed file> failed, so it could not be cross-checked)" using its failed_files.
    In "Coverage and limits", in addition to the lists of rule 16, list every coverage.unconfirmed_figures
    entry (carrier, topic, value [source_file], and the failed file that would have cross-checked it).
    Each such list entry is one line, and that same line must contain the value followed by
    "(unconfirmed: <failed file> failed, so it could not be cross-checked)", even when the entry sits
    under a heading such as "Unconfirmed figures"; a heading does not replace the label on the line.
    Never label any other figure unconfirmed.

MERGED FINDINGS:""", 1)


def write_briefing(merged, instructions=None, meta=None):
    """One writer call. If meta (a dict) is given, the call's cost/turns/seconds are stored in it."""
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    prompt = (instructions or WRITER_INSTRUCTIONS).format(merged=json.dumps(merged, indent=2))
    proc = subprocess.run(
        ["claude", "-p", "--tools", "", "--output-format", "json"],
        input=prompt, capture_output=True, text=True, env=env, timeout=900,
    )
    if proc.returncode != 0:
        sys.exit(f"writer claude call failed ({proc.returncode}):\n{proc.stderr or proc.stdout}")
    result = json.loads(proc.stdout)
    if result.get("is_error") or not result.get("result"):
        sys.exit(f"writer returned no briefing:\n{proc.stdout[:2000]}")
    if meta is not None:
        meta.update({"cost_usd": result.get("total_cost_usd"), "turns": result.get("num_turns"),
                     "seconds": round((result.get("duration_ms") or 0) / 1000, 1)})
    return result["result"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Carrier comparison briefing")
    parser.add_argument("--as-of", default=DEFAULT_AS_OF,
                        help=f"date the briefing is prepared, YYYY-MM-DD (default {DEFAULT_AS_OF})")
    parser.add_argument("--passes", action="store_true",
                        help="per-document pass + cross-document pass instead of carrier helpers")
    parser.add_argument("--docpass-run", metavar="RUN_ID",
                        help="with --passes: build from this saved doc-pass run instead of a new doc pass")
    args = parser.parse_args(argv)
    try:
        as_of = parse_as_of(args.as_of)
    except ValueError as e:
        parser.error(f"--as-of: {e}")  # clear message, exit code 2, before any helper runs
    if args.docpass_run and not args.passes:
        parser.error("--docpass-run needs --passes")
    if args.passes:
        return main_passes(as_of, args.docpass_run)

    start = time.monotonic()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    with ThreadPoolExecutor(max_workers=len(CARRIERS)) as pool:
        results = list(pool.map(run_helper, CARRIERS))
    helpers_done = time.monotonic()

    for carrier, _, error in results:
        print(f"helper {carrier}: {'FAILED - ' + error if error else 'ok'}")
    merged = merge(results)
    if not merged["carriers_succeeded"]:
        sys.exit("All helpers failed; no briefing written.")
    add_freshness(merged, as_of)

    RUNS.mkdir(exist_ok=True)
    merged_path = RUNS / f"{stamp}-merged.json"
    merged_path.write_text(json.dumps(merged, indent=2))

    writer_meta = {}
    briefing = write_briefing(merged, meta=writer_meta)
    if merged["failed_carriers"]:
        # Belt and braces: the missing carrier is always stated, whatever the writer did.
        note = "\n".join(f"- **{c}**: findings missing ({err})" for c, err in merged["failed_carriers"].items())
        briefing = f"> **Missing carriers**\n{note}\n\n{briefing}"
    briefing_path = RUNS / f"{stamp}-briefing.md"
    briefing_path.write_text(briefing)
    end = time.monotonic()
    # Pipeline stats for compare_briefings.py (added to the saved merged JSON only).
    helper_cost = 0.0
    for run_file in merged["helper_run_files"].values():
        helper_cost += json.loads((ROOT / run_file).read_text()).get("cost_usd") or 0
    merged["pipeline"] = {"mode": "default", "briefing_file": briefing_path.name,
                          "helpers_cost_usd": round(helper_cost, 4), "writer": writer_meta,
                          "total_cost_usd": round(helper_cost + (writer_meta.get("cost_usd") or 0), 4),
                          "wall_seconds": round(end - start, 1)}
    merged_path.write_text(json.dumps(merged, indent=2))

    print()
    print(briefing)
    print()
    print(f"Saved {merged_path.relative_to(ROOT)} and {briefing_path.relative_to(ROOT)}")
    print(f"Time taken: {end - start:.1f}s (helpers in parallel: {helpers_done - start:.1f}s, "
          f"writer: {end - helpers_done:.1f}s)")


def build_passes_merged(cross_record, as_of):
    """Same merged shape as default mode, built from the numbered doc-pass findings."""
    numbered = cross_record["numbered_findings"]
    results = [(c, {"run_file": cross_record["docpass_run"],
                    "findings": [f for f in numbered if f["carrier"] == c], "warnings": []}, None)
               for c in CARRIERS]
    merged = merge(results)
    # The doc pass returns no gap findings; make every topic present for every carrier
    # (an empty list means "not found in the documents", as in default mode).
    import helper
    for topic in helper.TOPICS:
        per_carrier = merged["findings_by_topic"].setdefault(topic, {})
        for c in merged["carriers_succeeded"]:
            per_carrier.setdefault(c, [])
    merged["comparability"] = comparability(merged)
    add_freshness(merged, as_of)
    by_id = {f["id"]: f for f in numbered}
    merged["relationships"] = [
        {"type": i["type"], "carriers": i["carriers"], "explanation": i["explanation"],
         "verified": i.get("verified"), "finding_ids": i["finding_ids"],
         "resolved_findings": [{"id": fid, "source_file": by_id[fid]["source_file"], "topic": by_id[fid]["topic"],
                                "value": by_id[fid]["value"]} if fid in by_id else {"id": fid, "source_file": None}
                               for fid in i["finding_ids"]]}
        for i in cross_record["model_issues"]
    ]
    merged["guarantee_date_overlaps"] = cross_record.get("guarantee_date_overlaps", [])
    return merged


# Which topics each kind of document normally supplies (decides "not found" vs "could not be checked").
KIND_TOPICS = {
    "contract": ["contract term", "termination notice", "liability limit per shipment", "on-time guarantee",
                 "contract effective date", "reporting schedule", "fuel surcharge"],
    "rates": ["base rate per mile", "fuel surcharge", "liftgate fee", "rate schedule effective date"],
    "performance": ["on-time performance", "damage rate", "performance period"],
    "brochure": ["marketing claims"],
}


def coverage(dp_record, merged, statuses=None):
    """Coverage in code: failed documents, gaps split into not_found / could_not_be_checked, and the
    comparisons a failure leaves incomplete. statuses (file -> status) defaults to the doc-pass record's."""
    import helper
    statuses = statuses or {n: d.get("status", "ok") for n, d in dp_record["documents"].items()}
    failures = {f["document"]: f for f in dp_record.get("failures", []) if f.get("stage") == "model_call"}
    failed = sorted(n for n, st in statuses.items() if st == "failed")
    failed_documents = [{"document": n, "category": failures.get(n, {}).get("category"),
                         "attempts": failures.get(n, {}).get("attempts"),
                         "message": failures.get(n, {}).get("message") or dp_record["documents"].get(n, {}).get("error")}
                        for n in failed]
    by_topic = merged["findings_by_topic"]
    not_found, unchecked, incomplete = [], [], []
    for carrier in merged["carriers_succeeded"]:
        docs = sorted(n for n in statuses if n.startswith(carrier + "_"))
        for topic in helper.TOPICS:
            relevant = [n for n in docs if topic in KIND_TOPICS.get(doc_kind(n), [])]
            bad = [n for n in relevant if n in failed]
            stated = [e for e in by_topic.get(topic, {}).get(carrier, []) if e.get("value") is not None]
            if not stated:
                if bad:
                    unchecked.append({"carrier": carrier, "topic": topic, "failed_files": bad})
                else:
                    not_found.append({"carrier": carrier, "topic": topic})
            if bad and len(relevant) >= 2 and len(bad) < len(relevant):
                incomplete.append({"comparison": "conflict check", "carrier": carrier, "topic": topic,
                                   "failed_files": bad,
                                   "reason": f"conflict check for {carrier} {topic} is incomplete: "
                                             f"{', '.join(bad)} failed"})
        pair = [n for n in docs if doc_kind(n) in ("contract", "performance")]
        pair_bad = [n for n in pair if n in failed]
        if pair_bad:
            files = ", ".join(pair_bad)
            incomplete.append({"comparison": "guarantee vs performance", "carrier": carrier, "topic": None,
                               "failed_files": pair_bad,
                               "reason": f"no guarantee-versus-performance comparison for {carrier}: {files} failed"})
            incomplete.append({"comparison": "contract date vs performance period", "carrier": carrier,
                               "topic": None, "failed_files": pair_bad,
                               "reason": f"no contract-date-versus-performance-period check for {carrier}: "
                                         f"{files} failed"})
    perf_bad = [n for n in failed if doc_kind(n) == "performance"]
    if perf_bad:
        incomplete.append({"comparison": "period comparison", "carrier": None, "topic": None,
                           "failed_files": perf_bad,
                           "reason": f"period comparison across carriers is incomplete: {', '.join(perf_bad)} failed"})
    # A figure that survived (its own document was read) for a carrier and topic whose conflict check is
    # incomplete could not be cross-checked against the failed document: one entry per surviving value.
    unconfirmed = [{"carrier": i["carrier"], "topic": i["topic"], "value": e["value"],
                    "source_file": e.get("source_file"), "failed_files": i["failed_files"]}
                   for i in incomplete if i["comparison"] == "conflict check"
                   for e in by_topic.get(i["topic"], {}).get(i["carrier"], []) if e.get("value") is not None]
    return {"documents_total": len(statuses), "documents_read": len(statuses) - len(failed),
            "failed_documents": failed_documents, "could_not_be_checked": unchecked,
            "not_found": not_found, "incomplete_comparisons": incomplete,
            "unconfirmed_figures": unconfirmed}


def main_passes(as_of, docpass_run=None):
    import cross_pass
    import doc_pass

    start = time.monotonic()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    statuses = None
    if docpass_run:
        dp_path = RUNS / f"{docpass_run}-docpass.json"
        if not dp_path.exists():
            print(f"error: run {docpass_run} has no final doc-pass file ({dp_path.relative_to(ROOT)}). "
                  f"If it crashed, finish it first with: python3 doc_pass.py --resume {docpass_run}", file=sys.stderr)
            sys.exit(2)
        dp_record = json.loads(dp_path.read_text())
        manifest_path = RUNS / docpass_run / "manifest.json"
        if manifest_path.exists():
            statuses = {n: d["status"] for n, d in json.loads(manifest_path.read_text())["documents"].items()}
        docpass_cost_now = 0.0
        print(f"doc pass: reusing {dp_path.name} (no new document calls; its own cost was "
              f"${dp_record['total_cost_usd']:.4f})")
    else:
        dp_record, dp_path = doc_pass.run()
        docpass_cost_now = dp_record["total_cost_usd"]
        print(f"doc pass: {dp_path.name}  ({sum(len(d['findings']) for d in dp_record['documents'].values())} "
              f"findings, ${dp_record['total_cost_usd']:.4f}, {dp_record['wall_seconds']}s)")
    failed_docs = {n: d.get("error") for n, d in dp_record["documents"].items() if d.get("status") == "failed"}
    for n, err in failed_docs.items():
        print(f"  FAILED {n}: {err}")
    cross_record, cross_path = cross_pass.run(as_of, dp_path)
    cm = cross_record["model_call"]
    print(f"cross pass: {cross_path.name}  ({len(cross_record['model_issues'])} issues, "
          f"${cm['cost_usd']:.4f}, {cm['seconds']}s)")

    merged = build_passes_merged(cross_record, as_of)
    merged["coverage"] = coverage(dp_record, merged, statuses)
    cov = merged["coverage"]
    print(f"coverage: {cov['documents_read']}/{cov['documents_total']} documents read, "
          f"{len(cov['could_not_be_checked'])} topic(s) could not be checked, "
          f"{len(cov['incomplete_comparisons'])} incomplete comparison(s)")
    RUNS.mkdir(exist_ok=True)
    merged_path = RUNS / f"{stamp}-passes-merged.json"
    merged_path.write_text(json.dumps(merged, indent=2))

    writer_meta = {}
    briefing = write_briefing(merged, PASSES_INSTRUCTIONS.replace("{documents_total}", str(cov["documents_total"])),
                              writer_meta)
    briefing_path = RUNS / f"{stamp}-passes-briefing.md"
    briefing_path.write_text(briefing)
    end = time.monotonic()

    total = docpass_cost_now + (cm.get("cost_usd") or 0) + (writer_meta.get("cost_usd") or 0)
    merged["pipeline"] = {"mode": "passes", "briefing_file": briefing_path.name,
                          "docpass_run": dp_path.name, "cross_run": cross_path.name,
                          "docpass_reused": bool(docpass_run),
                          "docpass_cost_usd": docpass_cost_now, "cross_cost_usd": cm.get("cost_usd"),
                          "writer": writer_meta, "total_cost_usd": round(total, 4),
                          "wall_seconds": round(end - start, 1)}
    merged_path.write_text(json.dumps(merged, indent=2))

    print()
    print(briefing)
    print()
    print(f"Saved {merged_path.relative_to(ROOT)} and {briefing_path.relative_to(ROOT)}")
    print(f"Total cost: ${total:.4f} (doc pass ${docpass_cost_now:.4f}{' (reused)' if docpass_run else ''}, "
          f"cross ${cm['cost_usd']:.4f}, "
          f"writer ${writer_meta.get('cost_usd') or 0:.4f})   Wall time: {end - start:.1f}s")


if __name__ == "__main__":
    main()
