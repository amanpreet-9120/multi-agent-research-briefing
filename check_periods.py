#!/usr/bin/env python3
"""Check period_covered in the newest file-mode helper run for each carrier.

Usage: python3 check_periods.py

The answer key below is written by hand from the documents; it is not read from any model output.
Exits non-zero on any failure.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"

# (carrier, topic, source_file or None for any, expected: substring the period must contain, or None for null)
KEY = [
    ("northline", "on-time performance", None, "Q1 2026"),
    ("northline", "damage rate", None, "Q1 2026"),
    ("redcliff", "on-time performance", None, "Q3 2025"),
    ("redcliff", "damage rate", None, "Q3 2025"),
    ("seaway", "on-time performance", "seaway_performance.txt", "Q1 2026"),
    ("seaway", "damage rate", None, "Q1 2026"),
    ("seaway", "on-time performance", "seaway_brochure.txt", None),
]
NULL_SUFFIXES = ("_rates.txt", "_contract.txt")

results = []


def report(ok, label, reason):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}  [{reason}]")


def newest_file_run(carrier):
    files = sorted(RUNS.glob(f"*-{carrier}.json"))  # file mode only; --mcp runs end in -mcp.json
    return files[-1] if files else None


def main():
    runs = {}
    for carrier in ("northline", "redcliff", "seaway"):
        path = newest_file_run(carrier)
        if path is None:
            report(False, f"{carrier}: file-mode run", "no runs/*-<carrier>.json found")
            continue
        runs[carrier] = json.loads(path.read_text())["findings"]
        print(f"{carrier}: {path.name}")
    print()

    for carrier, topic, source, expected in KEY:
        if carrier not in runs:
            continue
        label = f"{carrier} {topic}" + (f" from {source}" if source else "")
        found = [f for f in runs[carrier] if f["topic"] == topic and (source is None or f["source_file"] == source)]
        if source is None:  # ignore e.g. a brochure claim filed under the same topic
            found = [f for f in found if f["source_file"] and not f["source_file"].endswith("_brochure.txt")]
        if not found:
            report(False, label, "no such finding")
            continue
        periods = [f.get("period_covered") for f in found]
        if expected is None:
            report(all(p is None for p in periods), f"{label}: period_covered null", f"got {periods}")
        else:
            ok = all(p is not None and expected in p for p in periods)
            report(ok, f"{label}: period contains {expected!r}", f"got {periods}")

    for carrier, findings in runs.items():
        rc = [f for f in findings if (f.get("source_file") or "").endswith(NULL_SUFFIXES)]
        bad = [(f["topic"], f["source_file"], f.get("period_covered")) for f in rc if f.get("period_covered") is not None]
        report(not bad, f"{carrier}: all {len(rc)} rates/contract findings have period_covered null",
               f"non-null: {bad}" if bad else "all null")

    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
