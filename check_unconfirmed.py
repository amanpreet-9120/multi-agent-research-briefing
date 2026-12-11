#!/usr/bin/env python3
"""Test coordinator.coverage()'s "unconfirmed_figures" with hand-built coverage inputs. No model calls.

Usage: python3 check_unconfirmed.py   (exits non-zero on any failure)

An unconfirmed figure is a value that survived (its own document was read) for a carrier and topic
whose conflict check is incomplete because another relevant document of that carrier failed.
Each entry: carrier, topic, value, source_file, failed_files.
The hand-built doc-pass record and findings come from check_merge.py (cov_case, finding, perf).
"""
import sys

from check_merge import Q1, Q3, cov_case, finding, perf

FIELDS = {"carrier", "topic", "value", "source_file", "failed_files"}


def base(redcliff_fuel="12% applied to the linehaul charge", seaway_fuel="10% of the linehaul charge"):
    """Fuel surcharge figures from the rate sheets (the contracts state none), plus performance."""
    return {
        "northline": perf("northline", Q1) + [finding("fuel surcharge", "14% of the linehaul charge",
                                                      "northline_rates.txt", None)],
        "redcliff": perf("redcliff", Q3) + [finding("fuel surcharge", redcliff_fuel, "redcliff_rates.txt", None)],
        "seaway": perf("seaway", Q1) + [finding("fuel surcharge", seaway_fuel, "seaway_rates.txt", None)],
    }


def keyset(c):
    return sorted((u["carrier"], u["topic"], u["value"], u["source_file"], tuple(u["failed_files"]))
                  for u in c["unconfirmed_figures"])


def case_failed_contract_gives_entry():
    c = cov_case(base(), {"redcliff_contract.txt": "permission"})
    want = [("redcliff", "fuel surcharge", "12% applied to the linehaul charge", "redcliff_rates.txt",
             ("redcliff_contract.txt",))]
    fields_ok = all(set(u) == FIELDS for u in c["unconfirmed_figures"])
    return keyset(c) == want and fields_ok, f"unconfirmed={keyset(c)} fields_ok={fields_ok}"


def case_no_failure_none():
    c = cov_case(base())
    return c["unconfirmed_figures"] == [], f"unconfirmed={c['unconfirmed_figures']}"


def case_only_relevant_doc_failed():
    """Liability limit comes only from the contract: failed contract -> could_not_be_checked, not unconfirmed."""
    c = cov_case(base(), {"redcliff_contract.txt": "permission"})
    unchecked = ("redcliff", "liability limit per shipment") in {(u["carrier"], u["topic"]) for u in c["could_not_be_checked"]}
    leaked = [u for u in c["unconfirmed_figures"] if u["topic"] == "liability limit per shipment"]
    return unchecked and not leaked, f"liability could_not_be_checked={unchecked}; unconfirmed liability={leaked}"


def case_two_contracts_failed():
    c = cov_case(base(), {"redcliff_contract.txt": "permission", "seaway_contract.txt": "transient"})
    want = [("redcliff", "fuel surcharge", "12% applied to the linehaul charge", "redcliff_rates.txt",
             ("redcliff_contract.txt",)),
            ("seaway", "fuel surcharge", "10% of the linehaul charge", "seaway_rates.txt", ("seaway_contract.txt",))]
    northline = [u for u in c["unconfirmed_figures"] if u["carrier"] == "northline"]
    return keyset(c) == want and not northline, f"unconfirmed={keyset(c)}"


def case_both_sources_failed():
    """Both Redcliff fuel-surcharge sources failed: no surviving value -> could_not_be_checked, no entry."""
    f = base()
    f["redcliff"] = perf("redcliff", Q3)
    c = cov_case(f, {"redcliff_contract.txt": "permission", "redcliff_rates.txt": "transient"})
    unchecked = ("redcliff", "fuel surcharge") in {(u["carrier"], u["topic"]) for u in c["could_not_be_checked"]}
    return unchecked and c["unconfirmed_figures"] == [], \
        f"fuel could_not_be_checked={unchecked}; unconfirmed={keyset(c)}"


def case_null_value_none():
    c = cov_case(base(redcliff_fuel=None), {"redcliff_contract.txt": "permission"})
    return c["unconfirmed_figures"] == [], f"unconfirmed={keyset(c)}"


def case_performance_failed_not_unconfirmed():
    """A failed performance report leaves no conflict check incomplete (only one relevant performance
    document per carrier), so the contract's guarantee is not marked unconfirmed."""
    f = base()
    f["seaway"] = [finding("on-time guarantee", "97%", "seaway_contract.txt", None),
                   finding("fuel surcharge", "10% of the linehaul charge", "seaway_rates.txt", None)]
    c = cov_case(f, {"seaway_performance.txt": "transient"})
    return c["unconfirmed_figures"] == [], f"unconfirmed={keyset(c)}"


CASES = [
    ("failed contract leaves fuel conflict check incomplete -> one unconfirmed entry (all 5 fields)",
     case_failed_contract_gives_entry),
    ("no failure -> no unconfirmed entries", case_no_failure_none),
    ("topic whose only relevant document failed -> could_not_be_checked, NO unconfirmed entry",
     case_only_relevant_doc_failed),
    ("two failed contracts -> one entry per carrier, each with its own failed file", case_two_contracts_failed),
    ("both fuel-surcharge sources failed -> could_not_be_checked, no entry", case_both_sources_failed),
    ("null value -> no unconfirmed entry", case_null_value_none),
    ("failed performance report -> no unconfirmed entry", case_performance_failed_not_unconfirmed),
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
    print(f"\n{len(CASES) - failures}/{len(CASES)} passed (hand-built coverage inputs, no model calls)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
