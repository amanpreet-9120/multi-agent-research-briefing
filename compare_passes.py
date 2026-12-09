#!/usr/bin/env python3
"""Compare the newest doc-pass run with the newest file-mode helper run for each carrier.

Usage: python3 compare_passes.py

Findings are matched by (topic, source_file); wording is ignored. Where several findings share
a topic and source (e.g. marketing claims), they are paired by evidence quote (bullets and
whitespace normalised, one quote equal to or contained in the other). "Figures" are the numbers,
money amounts, percentages and dates in a value; two findings differ only if those differ.
Helper gap findings (value null, no source) are not findings and are left out.
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
CARRIERS = ("northline", "redcliff", "seaway")
FIGURE = re.compile(r"\d{4}-\d{2}-\d{2}|\$?\d[\d,]*(?:\.\d+)?%?")


def newest(pattern):
    files = sorted(RUNS.glob(pattern))
    return files[-1] if files else None


def figures(value):
    return sorted({m.replace(",", "") for m in FIGURE.findall(str(value or ""))})


def norm(ev):
    return " ".join((ev or "").replace("\n- ", " ").lstrip("- ").split()).lower()


def same(a, b):
    ea, eb = norm(a.get("evidence")), norm(b.get("evidence"))
    return bool(ea) and bool(eb) and (ea in eb or eb in ea)


def group(findings):
    out = {}
    for f in findings:
        if f.get("value") is None or not f.get("source_file"):
            continue
        out.setdefault((f["topic"], f["source_file"]), []).append(f)
    return out


def pair(hl, dl):
    """Pair findings within one (topic, source) key. Returns pairs, helper-only, doc-only."""
    if len(hl) == 1 and len(dl) == 1:
        return [(hl[0], dl[0])], [], []
    pairs, left = [], list(dl)
    only_h = []
    for h in hl:
        match = next((d for d in left if same(h, d)), None)
        if match is None:
            only_h.append(h)
        else:
            pairs.append((h, match))
            left.remove(match)
    return pairs, only_h, left


def main():
    dp_path = newest("*-docpass.json")
    if dp_path is None:
        raise SystemExit("No runs/*-docpass.json found; run doc_pass.py first")
    dp = json.loads(dp_path.read_text())
    print(f"doc pass: {dp_path.name}")

    helper_cost = helper_seconds = 0.0
    totals = {"only_helper": 0, "only_doc": 0, "figures_differ": 0}
    for carrier in CARRIERS:
        hp = newest(f"*-{carrier}.json")
        if hp is None:
            print(f"\n== {carrier}: no file-mode helper run found")
            continue
        hrun = json.loads(hp.read_text())
        helper_cost += hrun.get("cost_usd") or 0
        helper_seconds += hrun.get("seconds") or 0
        doc_findings = [f for name, d in dp["documents"].items() if name.startswith(carrier + "_")
                        for f in d["findings"]]
        hg, dg = group(hrun["findings"]), group(doc_findings)
        gaps = sorted(f["topic"] for f in hrun["findings"] if f.get("value") is None)

        only_h, only_d, differ = [], [], []
        for key in sorted(set(hg) | set(dg)):
            pairs, oh, od = pair(hg.get(key, []), dg.get(key, []))
            only_h += [(key, f) for f in oh]
            only_d += [(key, f) for f in od]
            for h, d in pairs:
                if figures(h["value"]) != figures(d["value"]):
                    differ.append((key, h["value"], d["value"]))

        print(f"\n== {carrier}: helper {hp.name}  "
              f"(helper gaps, not compared: {', '.join(gaps) or 'none'})")
        print("Found by the helper but not by the doc pass:")
        for (topic, src), f in only_h:
            print(f"  - [{topic}] {src}: {f['value']!r}")
        if not only_h:
            print("  none")
        print("Found by the doc pass but not by the helper:")
        for (topic, src), f in only_d:
            print(f"  - [{topic}] {src}: {f['value']!r}")
        if not only_d:
            print("  none")
        print("Topics where the figures differ:")
        for (topic, src), hv, dv in differ:
            print(f"  - [{topic}] {src}\n      helper:   {hv!r}  figures={figures(hv)}\n"
                  f"      doc pass: {dv!r}  figures={figures(dv)}")
        if not differ:
            print("  none")
        totals["only_helper"] += len(only_h)
        totals["only_doc"] += len(only_d)
        totals["figures_differ"] += len(differ)

    print("\n== Cost and time")
    print(f"  doc pass (10 calls):   ${dp['total_cost_usd']:.4f}   wall {dp['wall_seconds']}s   "
          f"sum of call times {dp['sum_call_seconds']}s")
    print(f"  helper (3 file runs):  ${helper_cost:.4f}   sum of call times {helper_seconds:.1f}s")
    if helper_cost:
        print(f"  doc pass / helper cost: {dp['total_cost_usd'] / helper_cost:.2f}x")
    print(f"\n  only in helper: {totals['only_helper']}   only in doc pass: {totals['only_doc']}   "
          f"figures differ: {totals['figures_differ']}")


if __name__ == "__main__":
    main()
