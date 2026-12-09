#!/usr/bin/env python3
"""Coordinator: runs helper.py for every carrier in parallel, merges the findings
in code, then makes ONE `claude -p` call to write a comparison briefing.

Usage: python3 coordinator.py

The writer model sees only the merged findings, never the raw documents.
"""
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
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
            }
            by_topic.setdefault(f["topic"], {}).setdefault(carrier, []).append(entry)

    # Every successful carrier appears under every topic; absent = empty list (not found).
    for topic in by_topic.values():
        for c in carriers_ok:
            topic.setdefault(c, [])

    # Flag a conflict only when one carrier has different values for the same topic coming
    # from DIFFERENT source files. Findings from the same file are parts of one statement.
    conflicts = []
    for topic, per_carrier in by_topic.items():
        if topic == "marketing claims":
            continue
        for c, entries in per_carrier.items():
            stated = [e for e in entries if e["value"] is not None]
            if len({e["source_file"] for e in stated}) > 1 and len({e["value"] for e in stated}) > 1:
                conflicts.append({
                    "topic": topic,
                    "carrier": c,
                    "values": [{"value": e["value"], "source_file": e["source_file"],
                                "document_date": e["document_date"]} for e in stated],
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


def write_briefing(merged):
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    prompt = WRITER_INSTRUCTIONS.format(merged=json.dumps(merged, indent=2))
    proc = subprocess.run(
        ["claude", "-p", "--tools", "", "--output-format", "json"],
        input=prompt, capture_output=True, text=True, env=env, timeout=900,
    )
    if proc.returncode != 0:
        sys.exit(f"writer claude call failed ({proc.returncode}):\n{proc.stderr or proc.stdout}")
    result = json.loads(proc.stdout)
    if result.get("is_error") or not result.get("result"):
        sys.exit(f"writer returned no briefing:\n{proc.stdout[:2000]}")
    return result["result"]


def main():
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

    RUNS.mkdir(exist_ok=True)
    merged_path = RUNS / f"{stamp}-merged.json"
    merged_path.write_text(json.dumps(merged, indent=2))

    briefing = write_briefing(merged)
    if merged["failed_carriers"]:
        # Belt and braces: the missing carrier is always stated, whatever the writer did.
        note = "\n".join(f"- **{c}**: findings missing ({err})" for c, err in merged["failed_carriers"].items())
        briefing = f"> **Missing carriers**\n{note}\n\n{briefing}"
    briefing_path = RUNS / f"{stamp}-briefing.md"
    briefing_path.write_text(briefing)
    end = time.monotonic()

    print()
    print(briefing)
    print()
    print(f"Saved {merged_path.relative_to(ROOT)} and {briefing_path.relative_to(ROOT)}")
    print(f"Time taken: {end - start:.1f}s (helpers in parallel: {helpers_done - start:.1f}s, "
          f"writer: {end - helpers_done:.1f}s)")


if __name__ == "__main__":
    main()
