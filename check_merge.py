#!/usr/bin/env python3
"""Test coordinator.merge() and its comparability step with hand-built findings. No model calls.

Usage: python3 check_merge.py   (exits non-zero on any failure)
"""
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

from coordinator import add_freshness, coverage, merge, parse_as_of

ROOT = Path(__file__).resolve().parent
AS_OF = date(2026, 4, 15)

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


def fresh_for(age_days, as_of=AS_OF):
    """Merge one dated finding of the given age and return its freshness label."""
    d = (AS_OF - timedelta(days=age_days)).isoformat()
    m = merge([ok_result("northline", [finding("fuel surcharge", "14%", "northline_rates.txt", None, d)])])
    add_freshness(m, as_of)
    e = m["findings_by_topic"]["fuel surcharge"]["northline"][0]
    return e["freshness"], e["age_days"], m


def case_boundaries():
    got = {age: fresh_for(age)[:2] for age in (90, 91, 180, 181)}
    want = {90: "current", 91: "ageing", 180: "ageing", 181: "stale"}
    ok = all(got[a][0] == want[a] and got[a][1] == a for a in want)
    stale_list = fresh_for(181)[2]["stale_findings"]
    ok = ok and len(stale_list) == 1 and stale_list[0]["age_days"] == 181 and fresh_for(180)[2]["stale_findings"] == []
    return ok, f"got={ {a: got[a][0] for a in got} }; stale_findings at 181 days={len(stale_list)}"


def case_undated():
    m = merge([ok_result("seaway", [finding("marketing claims", "over 99%", "seaway_brochure.txt", None, None)])])
    add_freshness(m, AS_OF)
    e = m["findings_by_topic"]["marketing claims"]["seaway"][0]
    ok = e["age_days"] is None and e["freshness"].startswith("age unknown") and len(m["undated_findings"]) == 1 \
        and m["stale_findings"] == []
    return ok, f"freshness={e['freshness']!r}; age_days={e['age_days']}; undated_findings={len(m['undated_findings'])}"


def case_as_of_changes_labels():
    # A document dated 2026-01-15: 90 days before 2026-04-15 (current), 181 days before 2026-07-15 (stale).
    m1 = merge([ok_result("northline", [finding("fuel surcharge", "14%", "northline_rates.txt", None, "2026-01-15")])])
    m2 = merge([ok_result("northline", [finding("fuel surcharge", "14%", "northline_rates.txt", None, "2026-01-15")])])
    add_freshness(m1, parse_as_of("2026-04-15"))
    add_freshness(m2, parse_as_of("2026-07-15"))
    l1 = m1["findings_by_topic"]["fuel surcharge"]["northline"][0]["freshness"]
    l2 = m2["findings_by_topic"]["fuel surcharge"]["northline"][0]["freshness"]
    return l1 == "current" and l2 == "stale", f"as-of 2026-04-15 -> {l1}; as-of 2026-07-15 -> {l2}"


def case_bad_date():
    try:
        parse_as_of("15/04/2026")
        return False, "parse_as_of accepted 15/04/2026"
    except ValueError as e:
        msg = str(e)
    # The CLI must reject it before any helper runs: clear message, exit 2, no traceback.
    proc = subprocess.run([sys.executable, str(ROOT / "coordinator.py"), "--as-of", "2026-13-40"],
                          capture_output=True, text=True, timeout=60)
    clear = "YYYY-MM-DD" in proc.stderr and "Traceback" not in proc.stderr and proc.returncode == 2
    return "YYYY-MM-DD" in msg and clear, f"error={msg!r}; cli exit={proc.returncode}; cli stderr last line={proc.stderr.strip().splitlines()[-1]!r}"


def single_carrier(findings):
    return merge([ok_result("seaway", findings)])


def case_reporting_schedule_vs_period():
    m = single_carrier([
        finding("reporting schedule", "within 15 days after each calendar quarter", "seaway_contract.txt", None),
        finding("performance period", "Q1 2026 (January to March)", "seaway_performance.txt", Q1),
        # Even if a contract clause is filed under the same topic, it must not be compared with a report.
        finding("performance period", "per calendar quarter", "seaway_contract.txt", None),
    ])
    return m["conflicts_detected"] == [], f"conflicts={m['conflicts_detected']}"


def case_fuel_rates_vs_contract():
    m = merge([ok_result("redcliff", [
        finding("fuel surcharge", "12% applied to the linehaul charge", "redcliff_rates.txt", None),
        finding("fuel surcharge", "15% of all linehaul charges", "redcliff_contract.txt", None),
    ])])
    c = [x for x in m["conflicts_detected"] if x["topic"] == "fuel surcharge"]
    srcs = {v["source_file"] for x in c for v in x["values"]}
    return len(c) == 1 and srcs == {"redcliff_rates.txt", "redcliff_contract.txt"}, f"conflicts={c}"


def case_two_performance_periods():
    m = single_carrier([
        finding("performance period", "Q4 2025 (October to December)", "seaway_performance.txt", "Q4 2025"),
        finding("performance period", "Q1 2026 (January to March)", "seaway_performance_q1.txt", Q1),
    ])
    c = [x for x in m["conflicts_detected"] if x["topic"] == "performance period"]
    return len(c) == 1 and len(c[0]["values"]) == 2, f"conflicts={c}"


def case_brochure_vs_performance():
    m = single_carrier([
        finding("on-time performance", "over 99% (marketing claim)", "seaway_brochure.txt", None, None),
        finding("on-time performance", "93.5%", "seaway_performance.txt", Q1),
    ])
    c = [x for x in m["conflicts_detected"] if x["topic"] == "on-time performance"]
    srcs = {v["source_file"] for x in c for v in x["values"]}
    return len(c) == 1 and srcs == {"seaway_brochure.txt", "seaway_performance.txt"}, f"conflicts={c}"


def case_contract_never_vs_performance():
    # Even under a cross-type topic, a contract clause is not compared with a performance report.
    m = single_carrier([
        finding("on-time performance", "97% guaranteed each quarter", "seaway_contract.txt", None),
        finding("on-time performance", "93.5%", "seaway_performance.txt", Q1),
    ])
    return m["conflicts_detected"] == [], f"conflicts={m['conflicts_detected']}"


ALL_DOCS = [f"{c}_{k}.txt" for c in ("northline", "redcliff", "seaway") for k in ("contract", "performance", "rates")] \
    + ["seaway_brochure.txt"]


def cov_case(findings_by_carrier, failed=None):
    """coverage() for a hand-built doc-pass record: all 10 documents, `failed` = {file: category}."""
    failed = failed or {}
    docs = {n: ({"status": "failed", "error": f"{n} failed"} if n in failed else {"status": "ok"}) for n in ALL_DOCS}
    failures = [{"document": n, "stage": "model_call", "category": cat, "attempts": 1, "message": f"{cat} error"}
                for n, cat in failed.items()]
    m = merge([ok_result(c, fs) for c, fs in findings_by_carrier.items()])
    return coverage({"documents": docs, "failures": failures}, m)


def full_findings():
    return {
        "northline": perf("northline", Q1) + [finding("on-time guarantee", "95%", "northline_contract.txt", None)],
        "redcliff": perf("redcliff", Q3) + [finding("fuel surcharge", "12%", "redcliff_rates.txt", None)],
        "seaway": perf("seaway", Q1) + [finding("on-time guarantee", "97%", "seaway_contract.txt", None)],
    }


def case_failed_contract_unchecked():
    c = cov_case(full_findings(), {"redcliff_contract.txt": "permission"})
    unchecked = {(u["carrier"], u["topic"]) for u in c["could_not_be_checked"]}
    nf = {(n["carrier"], n["topic"]) for n in c["not_found"]}
    want = {("redcliff", t) for t in ("contract term", "termination notice", "liability limit per shipment",
                                      "on-time guarantee", "contract effective date", "reporting schedule")}
    fuel_incomplete = any(i["comparison"] == "conflict check" and i["carrier"] == "redcliff"
                          and i["topic"] == "fuel surcharge" for i in c["incomplete_comparisons"])
    ok = (want <= unchecked and not (want & nf) and ("redcliff", "fuel surcharge") not in unchecked
          and fuel_incomplete and c["failed_documents"][0]["document"] == "redcliff_contract.txt"
          and c["failed_documents"][0]["category"] == "permission")
    return ok, (f"unchecked redcliff topics={sorted(t for car, t in unchecked if car == 'redcliff')}; "
                f"any in not_found={sorted(want & nf) or 'none'}; fuel conflict check incomplete={fuel_incomplete}")


def case_unstated_topic_not_found():
    c = cov_case(full_findings())
    nf = {(n["carrier"], n["topic"]) for n in c["not_found"]}
    ok = ("seaway", "liability limit per shipment") in nf and c["could_not_be_checked"] == []
    return ok, f"seaway liability in not_found={('seaway', 'liability limit per shipment') in nf}"


def case_failed_performance_incomplete():
    f = full_findings()
    f["seaway"] = [finding("on-time guarantee", "97%", "seaway_contract.txt", None)]
    c = cov_case(f, {"seaway_performance.txt": "transient"})
    gvp = [i for i in c["incomplete_comparisons"] if i["comparison"] == "guarantee vs performance"
           and i["carrier"] == "seaway"]
    unchecked = {u["topic"] for u in c["could_not_be_checked"] if u["carrier"] == "seaway"}
    ok = bool(gvp) and "seaway_performance.txt" in gvp[0]["reason"] and {"on-time performance", "damage rate"} <= unchecked
    return ok, f"incomplete={[i['reason'] for i in gvp]}; seaway unchecked={sorted(unchecked)}"


def case_no_failures_empty():
    c = cov_case(full_findings())
    ok = c["failed_documents"] == [] and c["incomplete_comparisons"] == [] and c["could_not_be_checked"] == [] \
        and c["documents_read"] == 10
    return ok, (f"failed={c['failed_documents']} incomplete={c['incomplete_comparisons']} "
                f"unchecked={c['could_not_be_checked']} read={c['documents_read']}/10")


CASES = [
    ("three carriers all Q1 2026 -> no entry", case_all_same),
    ("redcliff Q3 2025, others Q1 2026 -> one entry per topic naming redcliff Q3 2025", case_redcliff_differs),
    ("brochure finding with null period -> 'no period stated', not compared", case_brochure_null_period),
    ("carrier with no performance finding -> no crash, listed as missing", case_missing_performance),
    ("failed carrier -> no crash", case_failed_carrier),
    ("freshness: 90 current, 91 ageing, 180 ageing, 181 stale", case_boundaries),
    ("freshness: undated finding -> 'age unknown'", case_undated),
    ("freshness: --as-of changes the labels", case_as_of_changes_labels),
    ("freshness: bad date format -> clear error, no crash", case_bad_date),
    ("conflict: contract reporting schedule vs performance period -> no conflict", case_reporting_schedule_vs_period),
    ("conflict: fuel surcharge rate sheet vs contract -> conflict", case_fuel_rates_vs_contract),
    ("conflict: two performance periods from two performance reports -> conflict", case_two_performance_periods),
    ("conflict: brochure vs performance report on-time performance -> conflict", case_brochure_vs_performance),
    ("conflict: contract vs performance report under on-time performance -> no conflict",
     case_contract_never_vs_performance),
    ("coverage: failed contract -> its topics 'could not be checked', not 'not found'", case_failed_contract_unchecked),
    ("coverage: topic no read document states -> 'not found'", case_unstated_topic_not_found),
    ("coverage: failed performance report -> guarantee comparison incomplete", case_failed_performance_incomplete),
    ("coverage: no failures -> empty coverage lists", case_no_failures_empty),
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
