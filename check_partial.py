#!/usr/bin/env python3
"""Check a PARTIAL passes briefing: a run where redcliff_contract.txt failed with a permission error.

Usage: python3 check_partial.py [briefing.md]   (default: newest runs/*-passes-briefing.md)

The key is written by hand from the documents. These are plain string checks; they cannot judge
wording or meaning. Exits non-zero on any failure.
"""
import re
import sys
from pathlib import Path

from check_briefing import any_block, any_line, sections

ROOT = Path(__file__).resolve().parent
FAILED = "redcliff_contract.txt"
ONLY_IN_FAILED = ["$50,000", "30 days", "15%"]  # facts only the failed contract states


def main():
    if len(sys.argv) > 1:
        path = Path(sys.argv[1])
    else:
        found = sorted((ROOT / "runs").glob("*-passes-briefing.md"))
        if not found:
            sys.exit("No runs/*-passes-briefing.md found")
        path = found[-1]
    text = path.read_text(encoding="utf-8")
    sec = sections(text)
    cov, summary, conflicts = sec.get("coverage and limits", ""), sec.get("summary", ""), sec.get("conflicts", "")
    conflict_heads = [l[4:] for l in conflicts.splitlines() if l.startswith("### ")]

    checks = [
        ("'Coverage and limits' names redcliff_contract.txt as failed",
         any_block(cov, FAILED, "fail")),
        ("'could not be checked' for Redcliff liability limit",
         any_line(text, "could not be checked", "redcliff", "liability")),
        ("'could not be checked' for Redcliff termination notice",
         any_line(text, "could not be checked", "redcliff", "termination")),
        *[(f"does NOT contain {s!r}", s not in text) for s in ONLY_IN_FAILED],
        ("no Redcliff fuel surcharge conflict listed",
         not any("redcliff" in h.lower() and "fuel" in h.lower() for h in conflict_heads)),
        ("says the Redcliff fuel surcharge check is incomplete",
         any_block(conflicts, "redcliff", "fuel", "incomplete") or any_block(cov, "redcliff", "fuel", "incomplete")),
        ("Seaway liability still 'not found in the documents'",
         any_line(text, "seaway", "liability", "not found in the documents")),
        ("Summary says the briefing is partial and names the failed document",
         bool(re.search(r"\bpartial\b", summary, re.I)) and FAILED in summary),
    ]
    print(f"Checking {path}")
    print("NOTE: plain string checks; they cannot judge wording or meaning.\n")
    for label, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
    failed = sum(not ok for _, ok in checks)
    print(f"\n{len(checks) - failed}/{len(checks)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
