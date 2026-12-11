#!/usr/bin/env python3
"""Check a PARTIAL passes briefing: a run where redcliff_contract.txt failed with a permission error.

Usage: python3 check_partial.py [briefing.md]   (default: newest runs/*-passes-briefing.md)
       python3 check_partial.py --self-test        (check (c) on hand-written lines, no briefing)

The key is written by hand from the documents. These are plain string checks; they cannot judge
wording or meaning. Exits non-zero on any failure.

Unconfirmed figures (writer rule 21): with redcliff_contract.txt failed, the conflict check for the
Redcliff fuel surcharge is incomplete, so the surviving figure (12% [redcliff_rates.txt]) must carry
"unconfirmed" wherever it appears, and nothing else may be labelled unconfirmed: every other
carrier's documents for its topics were all read.
"""
import re
import sys
from pathlib import Path

from check_briefing import any_block, any_line, sections

ROOT = Path(__file__).resolve().parent
FAILED = "redcliff_contract.txt"
ONLY_IN_FAILED = ["$50,000", "30 days", "15%"]  # facts only the failed contract states
CARRIERS = ("northline", "redcliff", "seaway")
UNCONFIRMED = "12%"  # Redcliff fuel surcharge from redcliff_rates.txt; its cross-check source failed
FIGURE = re.compile(r"\$[\d,]+(?:\.\d+)?|\d+(?:\.\d+)?%")


def unlabelled_lines(text, figure):
    """Lines (or table rows) that contain `figure` but not the word 'unconfirmed'."""
    return [l.strip() for l in text.splitlines() if figure in l and "unconfirmed" not in l.lower()]


def wrongly_unconfirmed(text):
    """Lines where 'unconfirmed' labels something other than the Redcliff fuel surcharge: the nearest
    figure before the word must be 12%; with no figure before it, the line must name Redcliff and fuel;
    a table row must be the Redcliff fuel surcharge row. Lines with no figure that name no carrier
    (headings such as "Unconfirmed figures:") label nothing and are skipped."""
    bad = []
    for line in text.splitlines():
        low = line.lower()
        if not FIGURE.search(line) and not any(c in low for c in CARRIERS):
            continue
        for m in re.finditer("unconfirmed", low):
            before = FIGURE.findall(line[:m.start()])
            if line.lstrip().startswith("|"):
                ok = "redcliff" in low and "fuel" in low and (not before or before[-1] == UNCONFIRMED)
            elif before:
                ok = before[-1] == UNCONFIRMED
            else:
                ok = "redcliff" in low and "fuel" in low
            if not ok:
                bad.append(line.strip())
                break
    return bad


def self_test():
    """Check (c) on hand-written lines: a heading no longer fails; a wrong figure still does."""
    cases = [
        ("Unconfirmed figures:", []),
        ("### Unconfirmed figures", []),
        ("- Redcliff, fuel surcharge: 12% (unconfirmed: redcliff_contract.txt failed, so it could not be "
         "cross-checked) [redcliff_rates.txt]", []),
        ("Seaway 93.5% (unconfirmed: redcliff_contract.txt failed, so it could not be cross-checked)",
         ["Seaway 93.5% (unconfirmed: redcliff_contract.txt failed, so it could not be cross-checked)"]),
        ("Seaway on-time is unconfirmed", ["Seaway on-time is unconfirmed"]),
    ]
    failed = 0
    for line, want in cases:
        got = wrongly_unconfirmed(line)
        ok = got == want
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  (c) {'flags' if want else 'accepts'}: {line[:90]}")
    print(f"\n{len(cases) - failed}/{len(cases)} self-test cases passed")
    sys.exit(1 if failed else 0)


def main():
    if sys.argv[1:] == ["--self-test"]:
        self_test()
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
    # --- unconfirmed figures (rule 21) -------------------------------------------------------------
    table = sec.get("comparison table", "")
    bare = unlabelled_lines(text, UNCONFIRMED)
    wrong = wrongly_unconfirmed(text)
    checks += [
        ("(a) Redcliff fuel surcharge 12% appears in the Summary with 'unconfirmed' on the same line",
         any(UNCONFIRMED in l and "unconfirmed" in l.lower() for l in summary.splitlines())),
        ("(a) Redcliff fuel surcharge 12% appears in the comparison table with 'unconfirmed' in the same row",
         any(UNCONFIRMED in l and "unconfirmed" in l.lower() and "redcliff" in l.lower()
             for l in table.splitlines() if l.lstrip().startswith("|"))),
        ("(a) 12% never appears anywhere without 'unconfirmed' on the same line or table row",
         not bare),
        ("(b) 'Coverage and limits' lists the unconfirmed 12% with redcliff_contract.txt as the failed file",
         any_line(cov, "unconfirmed", UNCONFIRMED, FAILED)),
        ("(c) nothing labelled unconfirmed except the Redcliff fuel surcharge (Seaway/Northline stay unlabelled)",
         not wrong),
        ("(d) does NOT contain '50,000' (with or without $)", "50,000" not in text),
    ]
    details = {"(a) 12% never": bare, "(c) nothing": wrong}
    print(f"Checking {path}")
    print("NOTE: plain string checks; they cannot judge wording or meaning.\n")
    for label, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
        for prefix, lines in details.items():
            if not ok and label.startswith(prefix):
                for l in lines:
                    print(f"        {l[:150]}")
    failed = sum(not ok for _, ok in checks)
    print(f"\n{len(checks) - failed}/{len(checks)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
