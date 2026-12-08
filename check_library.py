"""Check the freight-carrier document library in library/ against expected_facts.json.

Checks:
  * every expected string appears in its file (exact, case-sensitive)
  * seaway_contract.txt contains none of: liability, liable, indemnity, insurance, insured
  * redcliff_contract.txt states the 15% fuel surcharge inside Section 4
  * seaway_brochure.txt is undated (no year printed)
  * every file is 150 to 250 words
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "library"
FORBIDDEN = ["liability", "liable", "indemnity", "insurance", "insured"]


def main():
    facts = json.loads((ROOT / "expected_facts.json").read_text())
    failures = 0

    def report(ok, label, detail=""):
        nonlocal failures
        failures += not ok
        print(f"{'OK  ' if ok else 'FAIL'} {label}{(': ' + detail) if detail else ''}")

    print("EXPECTED STRINGS")
    extra = sorted(p.name for p in LIBRARY.glob("*.txt") if p.name not in facts)
    for name, strings in facts.items():
        path = LIBRARY / name
        if not path.exists():
            report(False, name, "file missing")
            continue
        text = path.read_text(encoding="utf-8")
        missing = [s for s in strings if s not in text]
        words = len(text.split())
        report(not missing, f"{name:<26} {len(strings) - len(missing)}/{len(strings)} strings",
               f"missing {missing}" if missing else "")
        report(150 <= words <= 250, f"{name:<26} {words} words", "" if 150 <= words <= 250 else "outside 150-250")
    if extra:
        report(False, "library", f"files with no expected facts: {extra}")

    print("\nSPECIAL CHECKS")
    seaway = (LIBRARY / "seaway_contract.txt").read_text(encoding="utf-8").lower()
    found = [w for w in FORBIDDEN if w in seaway]
    report(not found, "seaway_contract.txt has no liability wording",
           f"found {found}" if found else f"none of {', '.join(FORBIDDEN)}")

    redcliff = (LIBRARY / "redcliff_contract.txt").read_text(encoding="utf-8")
    m = re.search(r"Section 4(.*?)Section 5", redcliff, re.S)
    report(bool(m and "15%" in m.group(1)), "redcliff_contract.txt states 15% fuel surcharge in Section 4")

    brochure = (LIBRARY / "seaway_brochure.txt").read_text(encoding="utf-8")
    years = re.findall(r"\b(?:19|20)\d{2}\b", brochure)
    report(not years, "seaway_brochure.txt is undated", f"found {years}" if years else "")

    print(f"\n{'ALL CHECKS PASSED' if not failures else f'{failures} CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
