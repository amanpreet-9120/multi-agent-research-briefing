#!/usr/bin/env python3
"""Test doc_pass.py failure handling with a stub call_document. NO model calls, no cost.

Usage: python3 check_failures.py   (exits non-zero on any failure)
"""
import json
import sys

import doc_pass
import helper

DOC = "redcliff_contract.txt"
TEXT = (helper.LIBRARY / DOC).read_text(encoding="utf-8")
FIRST_LINE = next(l for l in TEXT.splitlines() if l.strip())


def valid_stdout(file_name, extra_findings=()):
    finding = {"topic": "liability limit per shipment", "value": "stub", "evidence": FIRST_LINE
               if file_name == DOC else next(l for l in (helper.LIBRARY / file_name).read_text().splitlines() if l.strip()),
               "source_file": file_name, "document_date": None, "period_covered": None}
    return json.dumps({"type": "result", "is_error": False, "num_turns": 1, "duration_ms": 0,
                       "total_cost_usd": 0.0, "structured_output": {"findings": [finding, *extra_findings]}})


def ok_raw(file_name, extra=()):
    return {"returncode": 0, "stdout": valid_stdout(file_name, extra), "stderr": "", "timed_out": False}


TIMEOUT = {"returncode": None, "stdout": "", "stderr": "", "timed_out": True}
BAD_JSON = {"returncode": 0, "stdout": '{"findings": [ {"topic": "x", ', "stderr": "", "timed_out": False}
PERMISSION = {"returncode": 1, "stderr": "", "timed_out": False,
              "stdout": json.dumps({"is_error": True, "result": "Permission denied: request refused",
                                    "permission_denials": [{"tool_name": "x"}]})}


class Stub:
    """Scripted call_document: plays `script` (list of raw results or exceptions) per call, then `then`."""

    def __init__(self, script, then=None):
        self.script, self.then, self.calls, self.corrections = list(script), then, 0, []

    def __call__(self, file_name, text, correction=None):
        self.calls += 1
        self.corrections.append(correction)
        step = self.script.pop(0) if self.script else (self.then or ok_raw(file_name))
        if isinstance(step, Exception):
            raise step
        return step


def with_stub(stub, fn):
    saved_call, saved_sleep = doc_pass.call_document, doc_pass.SLEEP
    sleeps = []
    doc_pass.call_document, doc_pass.SLEEP = stub, sleeps.append
    try:
        return fn(), sleeps
    finally:
        doc_pass.call_document, doc_pass.SLEEP = saved_call, saved_sleep


def one(stub):
    (name, doc), sleeps = with_stub(stub, lambda: doc_pass.run_one(DOC))
    return doc, sleeps


def case_timeout_twice():
    doc, sleeps = one(Stub([TIMEOUT, TIMEOUT]))
    ok = doc["status"] == "retried_ok" and doc["attempts"] == 3 and sleeps == [1, 3] and "failure" not in doc
    return ok, f"status={doc['status']} attempts={doc['attempts']} waits={sleeps}"


def case_timeout_always():
    doc, sleeps = one(Stub([], then=TIMEOUT))
    f = doc.get("failure", {})
    ok = (doc["status"] == "failed" and f.get("attempts") == 3 and f.get("category") == "transient"
          and f.get("retryable") is True and f.get("stage") == "model_call" and sleeps == [1, 3])
    return ok, f"status={doc['status']} attempts={f.get('attempts')} category={f.get('category')} retryable={f.get('retryable')}"


def case_bad_json_then_valid():
    stub = Stub([BAD_JSON])
    doc, _ = one(stub)
    corr = stub.corrections[1] or ""
    prompt = doc_pass.build_prompt(DOC, TEXT, corr)
    ok = (doc["status"] == "retried_ok" and doc["attempts"] == 2 and "not valid JSON" in corr
          and BAD_JSON["stdout"] in corr and "not valid JSON" in prompt and stub.corrections[0] is None)
    return ok, f"status={doc['status']} attempts={doc['attempts']} retry prompt has error={'not valid JSON' in prompt} has bad output={BAD_JSON['stdout'] in corr}"


def case_bad_json_twice():
    doc, sleeps = one(Stub([BAD_JSON, BAD_JSON]))
    f = doc.get("failure", {})
    ok = doc["status"] == "failed" and f.get("attempts") == 2 and f.get("category") == "validation" and not sleeps
    return ok, f"status={doc['status']} attempts={f.get('attempts')} category={f.get('category')}"


def case_permission():
    stub = Stub([], then=PERMISSION)
    doc, sleeps = one(stub)
    f = doc.get("failure", {})
    ok = (doc["status"] == "failed" and f.get("attempts") == 1 and stub.calls == 1 and f.get("category") == "permission"
          and f.get("retryable") is False and not sleeps)
    return ok, f"status={doc['status']} attempts={f.get('attempts')} calls={stub.calls} category={f.get('category')}"


def case_missing_file():
    stub = Stub([], then=None)
    stub.script = [FileNotFoundError("gone")] * 5
    doc, sleeps = one(stub)
    f = doc.get("failure", {})
    ok = (doc["status"] == "failed" and f.get("category") == "business" and f.get("attempts") == 1
          and stub.calls == 1 and f.get("retryable") is False and not sleeps)
    return ok, f"status={doc['status']} category={f.get('category')} attempts={f.get('attempts')} calls={stub.calls}"


def case_one_fails_nine_continue():
    def stub(file_name, text, correction=None):
        return PERMISSION if file_name == DOC else ok_raw(file_name)
    (record, _), _ = with_stub(stub, lambda: doc_pass.run(save=False))
    statuses = {n: d["status"] for n, d in record["documents"].items()}
    ok_count = sum(s == "ok" for s in statuses.values())
    ok = (len(statuses) == 10 and statuses[DOC] == "failed" and ok_count == 9
          and [f["document"] for f in record["failures"]] == [DOC])
    return ok, f"ok={ok_count} failed={[n for n, s in statuses.items() if s == 'failed']} failures={len(record['failures'])}"


def case_unverified_removes_one():
    bad = {"topic": "termination notice", "value": "invented", "evidence": "This sentence is not in the document.",
           "source_file": DOC, "document_date": None, "period_covered": None}
    doc, _ = one(Stub([ok_raw(DOC, [bad])]))
    f = doc.get("failure", {})
    removed = f.get("removed", [])
    ok = (doc["status"] == "ok" and len(doc["findings"]) == 1 and doc["findings"][0]["value"] == "stub"
          and f.get("category") == "unverified" and f.get("stage") == "verification" and f.get("retryable") is False
          and len(removed) == 1 and removed[0]["value"] == "invented" and removed[0]["partial"] is False
          and "invented" in f.get("message", "") and len(f.get("partial", [])) == 1)
    return ok, f"kept={[x['value'] for x in doc['findings']]} removed={[r['value'] for r in removed]} category={f.get('category')}"


CASES = [
    ("timeout twice then success -> retried_ok, 3 attempts", case_timeout_twice),
    ("timeout every time -> failed after 3 attempts, transient, retryable", case_timeout_always),
    ("bad_json then valid after correction -> retried_ok, retry prompt has the error", case_bad_json_then_valid),
    ("bad_json twice -> failed after 2 attempts, validation", case_bad_json_twice),
    ("permission -> failed, 1 attempt, no retry", case_permission),
    ("missing file -> failed, business, 1 attempt", case_missing_file),
    ("one document failing does not stop the other nine", case_one_fails_nine_continue),
    ("unverified quote removes only that finding", case_unverified_removes_one),
]


def main():
    failures = 0
    for label, fn in CASES:
        try:
            ok, reason = fn()
        except Exception as e:
            ok, reason = False, f"crashed: {type(e).__name__}: {e}"
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}  [{reason}]")
    print(f"\n{len(CASES) - failures}/{len(CASES)} passed (stub call_document, no model calls)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
