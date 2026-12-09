#!/usr/bin/env python3
"""Check a carrier comparison briefing with plain string tests.

Usage: python3 check_briefing.py [briefing.md | --file briefing.md]   (default: newest runs/*-briefing.md)

These are STRING checks only: they confirm that expected figures, file names and phrases
are present (or absent) in the right sections. They cannot judge wording, accuracy of
reasoning, or meaning.
"""
import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def sections(text):
    """Split the briefing into {heading_lower: body} on '## ' headings."""
    out, current = {}, None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip().lower()
            out[current] = []
        elif current is not None:
            out[current].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def blocks(text):
    """Paragraph-like blocks separated by blank lines."""
    return [b for b in re.split(r"\n\s*\n", text) if b.strip()]


def any_line(text, *needles):
    return any(all(n.lower() in line.lower() for n in needles) for line in text.splitlines())


def any_block(text, *needles):
    return any(all(n.lower() in b.lower() for n in needles) for b in blocks(text))


KEY_CHECKS = 8  # the first 8 checks are the key checks; the rest were added later (freshness)


def run_checks(text):
    """Return [(label, ok)] for a briefing's text."""
    sec = sections(text)
    conflicts = sec.get("conflicts", "")
    not_found = sec.get("not found", "")
    not_comparable = sec.get("things that cannot be compared", "")
    stale = sec.get("stale or undated figures", "")

    entries = [l[4:].strip() for l in conflicts.splitlines() if l.startswith("### ")]

    checks = [
        ("Redcliff fuel surcharge: 12% with redcliff_rates.txt and 15% with redcliff_contract.txt",
         any_line(text, "12%", "redcliff_rates.txt") and any_line(text, "15%", "redcliff_contract.txt")),
        ("Seaway liability reported as not found (in Not found section)",
         any_line(not_found, "seaway", "liability", "not found")),
        ("'Q3 2025' appears and Redcliff is under 'Things that cannot be compared'",
         "Q3 2025" in text and any_block(not_comparable, "redcliff", "Q3 2025")),
        ("'over 99%' claim appears together with '93.5%'",
         any_block(text, "over 99%", "93.5%")),
        ("'93.5%' and '97%' appear", "93.5%" in text and "97%" in text),
        ("'96.2%' and '95%' appear", "96.2%" in text and "95%" in text),
        ("Seaway effective date is NOT listed under Not found",
         bool(not_found) and not any_line(not_found, "seaway", "effective")),
        (f"Conflicts has exactly 2 entries: Redcliff fuel surcharge + Seaway on-time performance "
         f"(found {len(entries)}: {entries})",
         len(entries) == 2
         and any("redcliff" in e.lower() and "fuel" in e.lower() for e in entries)
         and any("seaway" in e.lower() and "on-time performance" in e.lower() for e in entries)),
        ("'Stale or undated figures' mentions redcliff_performance.txt and seaway_brochure.txt",
         bool(stale) and "redcliff_performance.txt" in stale and "seaway_brochure.txt" in stale),
        ("'Stale or undated figures' does not mention northline_performance.txt or seaway_performance.txt",
         bool(stale) and "northline_performance.txt" not in stale and "seaway_performance.txt" not in stale),
    ]

    return checks


def main():
    parser = argparse.ArgumentParser(description="String checks on a briefing")
    parser.add_argument("briefing", nargs="?", help="briefing file (default: newest runs/*-briefing.md)")
    parser.add_argument("--file", dest="file", help="briefing file (same as the positional argument)")
    args = parser.parse_args()
    target = args.file or args.briefing
    if target:
        path = Path(target)
    else:
        found = sorted((ROOT / "runs").glob("*-briefing.md"))
        if not found:
            sys.exit("No runs/*-briefing.md found")
        path = found[-1]
    text = path.read_text(encoding="utf-8")
    checks = run_checks(text)

    print(f"Checking {path}")
    print("NOTE: these are plain string checks. They confirm figures and phrases are present or")
    print("absent where expected; they cannot judge wording, reasoning or meaning.\n")
    for label, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
    failed = sum(not ok for _, ok in checks)
    print(f"\n{len(checks) - failed}/{len(checks)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
