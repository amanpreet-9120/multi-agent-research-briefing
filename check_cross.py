#!/usr/bin/env python3
"""Check the newest cross-document run (runs/*-cross.json) against a hand-written answer key.

Usage: python3 check_cross.py   (exits non-zero on any failure)

The key is written by hand from the documents, not read from model output. Checks are string
tests on the saved run; they cannot judge the quality of an explanation.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
results = []


def report(ok, label, reason):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}  [{reason}]")


def issues_of(run, kind, carrier):
    return [i for i in run["model_issues"]
            if i["type"] == kind and carrier in [c.lower() for c in i["carriers"]]]


def text_has(issue, *needles):
    t = issue["explanation"].lower()
    return all(n.lower() in t for n in needles)


def main():
    files = sorted((ROOT / "runs").glob("*-cross.json"))
    if not files:
        sys.exit("No runs/*-cross.json found")
    run = json.loads(files[-1].read_text())
    code = run["code_results"]
    print(f"Checking {files[-1].name}\n")

    # Code step: Redcliff fuel surcharge conflict, 12% and 15%, both files.
    c = [x for x in code["conflicts"] if x["carrier"] == "redcliff" and x["topic"] == "fuel surcharge"]
    vals = " ".join(v["value"] for x in c for v in x["values"])
    srcs = {v["source_file"] for x in c for v in x["values"]}
    ok = bool(c) and "12%" in vals and "15%" in vals and srcs == {"redcliff_rates.txt", "redcliff_contract.txt"}
    report(ok, "code: redcliff fuel surcharge conflict (12% and 15%, both source files)",
           f"values={vals!r} sources={sorted(srcs)}")

    # Code step: Seaway liability gap.
    gap = any(g["carrier"] == "seaway" and g["topic"] == "liability limit per shipment" for g in code["gaps"])
    report(gap, "code: seaway liability limit per shipment gap", f"found={gap}")

    # Model step.
    def model_check(label, kind, carrier, needles, extra=None):
        cands = issues_of(run, kind, carrier)
        hit = [i for i in cands if text_has(i, *needles) and (extra is None or extra(i))]
        report(bool(hit), label,
               f"{len(cands)} {kind} issue(s) for {carrier}; matching={[i['finding_ids'] for i in hit] or 'none'}"
               + ("" if hit or not cands else f"; first explanation={cands[0]['explanation'][:160]!r}"))

    below = lambda i: bool(re.search(r"\b(below|under|short|miss(es|ed)?|fails?|falls?)\b", i["explanation"], re.I))
    meets = lambda i: bool(re.search(r"\b(meets?|met|exceeds?|exceeded|above|satisf\w+|beats?|beaten|surpass\w*|higher than)\b", i["explanation"], re.I))
    model_check("model: guarantee_vs_performance seaway 93.5% below 97%",
                "guarantee_vs_performance", "seaway", ["93.5%", "97%"], below)
    model_check("model: guarantee_vs_performance northline 96.2% meets 95%",
                "guarantee_vs_performance", "northline", ["96.2%", "95%"], meets)
    model_check("model: claim_contradicted seaway brochure over 99% vs 93.5%",
                "claim_contradicted", "seaway", ["99%", "93.5%"])
    model_check("model: target_only redcliff", "target_only", "redcliff", [])
    model_check("model: date_inconsistency seaway (Q1 2026 starts before 2026-03-05)",
                "date_inconsistency", "seaway", ["Q1 2026", "2026-03-05"])

    unverified = [(i["type"], i["carriers"], i.get("problems")) for i in run["model_issues"] if not i.get("verified")]
    report(not unverified, "no unverified issues", f"unverified={unverified or 'none'}")

    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    print("Note: string checks on the saved run; they cannot judge the quality of an explanation.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
