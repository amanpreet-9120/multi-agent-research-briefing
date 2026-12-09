#!/usr/bin/env python3
"""Test coordinator.merge() and its comparability step with hand-built findings. No model calls.

Usage: python3 check_merge.py   (exits non-zero on any failure)
"""
import sys

from coordinator import merge

Q1, Q3 = "Q1 2026 (January to March)", "Q3 2025 (July to September)"


def finding(topic, value, source, period, date="2026-04-01"):
    return {"topic": topic, "value": value, "evidence": f"{topic}: {value}", "source_file": source,
            "document_date": date, "period_covered": period, "verified": True}


def perf(carrier, period, on_time="95.0%", damage="0.5%"):
    src = f"{carrier}_performance.txt"
    return [finding("on-time performance", on_time, src, period), finding("damage rate", damage, src, period)]


def ok_result(carrier, findings):
    return (carrier, {"run_file": f"runs/test-{carrier}.json", "findings": findings, "warnings": []}, None)


def failed(carrier):
    return (carrier, None, "helper exited 1: simulated failure")


def entries(m, topic=None, reason=None):
    return [e for e in m["comparability"]
            if (topic is None or e["topic"] == topic) and (reason is None or e["reason"] == reason)]


def case_all_same():
    m = merge([ok_result(c, perf(c, Q1)) for c in ("northline", "redcliff", "seaway")])
    return m["comparability"] == [], f"comparability={m['comparability']}"


def case_redcliff_differs():
    m = merge([ok_result("northline", perf("northline", Q1)),
               ok_result("redcliff", perf("redcliff", Q3)),
               ok_result("seaway", perf("seaway", Q1))])
    results = []
    for topic in ("on-time performance", "damage rate"):
        es = entries(m, topic, "periods differ")
        red = [c for e in es for c in e["carriers"] if c["carrier"] == "redcliff"]
        results.append(len(es) == 1 and len(red) == 1 and "Q3 2025" in red[0]["period_covered"]
                       and red[0]["source_file"] == "redcliff_performance.txt")
    only_two = len(m["comparability"]) == 2
    return all(results) and only_two, f"per-topic ok={results}; total entries={len(m['comparability'])}"


def case_brochure_null_period():
    seaway = perf("seaway", Q1) + [finding("on-time performance", "over 99%", "seaway_brochure.txt", None, None)]
    m = merge([ok_result("northline", perf("northline", Q1)), ok_result("seaway", seaway)])
    nps = entries(m, "on-time performance", "no period stated")
    named = nps and nps[0]["carriers"][0]["source_file"] == "seaway_brochure.txt"
    # The brochure figure must not be pulled into a period comparison.
    compared = [c for e in entries(m, reason="periods differ") for c in e["carriers"]]
    leaked = any(c["source_file"] == "seaway_brochure.txt" for c in compared)
    return bool(named) and len(nps) == 1 and not leaked and not entries(m, reason="periods differ"), \
        f"no-period entries={nps}; periods-differ entries={entries(m, reason='periods differ')}"


def case_missing_performance():
    redcliff_no_perf = [finding("base rate per mile", "$1.95 per mile", "redcliff_rates.txt", None)]
    m = merge([ok_result("northline", perf("northline", Q1)),
               ok_result("redcliff", redcliff_no_perf),
               ok_result("seaway", perf("seaway", Q1))])
    miss = entries(m, reason="no performance finding")
    listed = all(any(c["carrier"] == "redcliff" for c in e["carriers"]) for e in miss)
    topics = sorted(e["topic"] for e in miss)
    return listed and topics == ["damage rate", "on-time performance"] and not entries(m, reason="periods differ"), \
        f"missing entries={[(e['topic'], [c['carrier'] for c in e['carriers']]) for e in miss]}"


def case_failed_carrier():
    m = merge([ok_result("northline", perf("northline", Q1)), failed("redcliff"),
               ok_result("seaway", perf("seaway", Q1))])
    in_failed = "redcliff" in m["failed_carriers"]
    no_redcliff = all(c["carrier"] != "redcliff" for e in m["comparability"] for c in e["carriers"])
    return in_failed and no_redcliff and m["comparability"] == [], \
        f"failed_carriers={list(m['failed_carriers'])}; comparability={m['comparability']}"


CASES = [
    ("three carriers all Q1 2026 -> no entry", case_all_same),
    ("redcliff Q3 2025, others Q1 2026 -> one entry per topic naming redcliff Q3 2025", case_redcliff_differs),
    ("brochure finding with null period -> 'no period stated', not compared", case_brochure_null_period),
    ("carrier with no performance finding -> no crash, listed as missing", case_missing_performance),
    ("failed carrier -> no crash", case_failed_carrier),
]


def main():
    failures = 0
    for label, fn in CASES:
        try:
            ok, reason = fn()
        except Exception as e:  # a crash is a failure, reported rather than raised
            ok, reason = False, f"crashed: {type(e).__name__}: {e}"
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}  [{reason}]")
    print(f"\n{len(CASES) - failures}/{len(CASES)} passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
