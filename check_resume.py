#!/usr/bin/env python3
"""Test doc_pass.py manifest and resume with a stub call_document. NO model calls, no cost.

Usage: python3 check_resume.py   (exits non-zero on any failure)

Each case works in its own temporary folder holding a copy of library/ and an empty runs/,
so the real library and runs are never touched. The crash case runs in a child process,
because FAULT_INJECT="crash_after:N" ends the process with os._exit.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import doc_pass
import helper

ROOT = Path(__file__).resolve().parent
FAIL_DOC = "redcliff_contract.txt"
CHANGE_DOC = "seaway_rates.txt"


class Stub:
    """Deterministic call_document: one finding quoting the document's first line. Counts calls."""

    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def __call__(self, file_name, text, correction=None):
        self.calls.append(file_name)
        if file_name in self.fail:
            return {"returncode": 1, "stderr": "", "timed_out": False,
                    "stdout": json.dumps({"is_error": True, "result": "Permission denied: refused",
                                          "permission_denials": [{"tool_name": "x"}]})}
        first = next(l for l in text.splitlines() if l.strip())
        finding = {"topic": "marketing claims", "value": f"stub for {file_name}", "evidence": first,
                   "source_file": file_name, "document_date": None, "period_covered": None}
        return {"returncode": 0, "stderr": "", "timed_out": False,
                "stdout": json.dumps({"type": "result", "is_error": False, "num_turns": 1, "duration_ms": 0,
                                      "total_cost_usd": 0.0, "structured_output": {"findings": [finding]}})}


SANDBOXES = []


def sandbox():
    tmp = Path(tempfile.mkdtemp(prefix="docpass-test-"))
    SANDBOXES.append(tmp)
    shutil.copytree(helper.LIBRARY, tmp / "library")
    (tmp / "runs").mkdir()
    return tmp


def use(tmp, stub):
    doc_pass.LIBRARY_DIR, doc_pass.RUNS_DIR = tmp / "library", tmp / "runs"
    doc_pass.call_document, doc_pass.SLEEP = stub, (lambda s: None)


def run_quiet(**kw):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        record, path = doc_pass.run(**kw)
    return record, path, out.getvalue()


def child_crash(tmp, n):
    """Start a new run in a child process that crashes after n documents. Returns (exit code, run_id)."""
    env = {**os.environ, "FAULT_INJECT": f"crash_after:{n}"}
    proc = subprocess.run([sys.executable, str(ROOT / "check_resume.py"), "--child", str(tmp)],
                          capture_output=True, text=True, env=env, timeout=120)
    run_ids = [p.name for p in (tmp / "runs").iterdir() if p.is_dir()]
    return proc.returncode, (run_ids[0] if len(run_ids) == 1 else None)


def comparable(record):
    keep = ("status", "attempts", "findings", "warnings", "dropped_null_findings", "cost_usd")
    return {n: {k: d.get(k) for k in keep} for n, d in record["documents"].items()}


# ---------- cases ----------

def case_a_crash_after_4(state):
    tmp = sandbox()
    code, run_id = child_crash(tmp, 4)
    folder = tmp / "runs" / run_id
    m = json.loads((folder / "manifest.json").read_text())
    statuses = [d["status"] for d in m["documents"].values()]
    done = [n for n, d in m["documents"].items() if d["status"] in ("ok", "retried_ok")]
    files = sorted(p.name for p in (folder / "docs").iterdir())
    state.update(tmp=tmp, run_id=run_id, crashed_done=done)
    ok = (code == 17 and len(done) == 4 and statuses.count("pending") == 6
          and files == sorted(f"{n}.json" for n in done) and len(m["library"]) == 10)
    return ok, f"exit={code} done={len(done)} pending={statuses.count('pending')} doc files={len(files)}"


def case_b_resume_after_crash(state):
    tmp, run_id = state["tmp"], state["run_id"]
    stub = Stub()
    use(tmp, stub)
    record, _, _ = run_quiet(resume_id=run_id)
    state["resumed_record"] = record
    ok = (len(stub.calls) == 6 and sorted(record["skipped"]) == sorted(state["crashed_done"])
          and len(record["documents"]) == 10 and all(d["status"] == "ok" for d in record["documents"].values())
          and not set(stub.calls) & set(state["crashed_done"]))
    return ok, f"calls={len(stub.calls)} skipped={len(record['skipped'])} final documents={len(record['documents'])}"


def case_c_only_failed_rerun(state):
    tmp = sandbox()
    use(tmp, Stub(fail=[FAIL_DOC]))
    first, _, _ = run_quiet()
    stub = Stub()
    use(tmp, stub)
    record, _, _ = run_quiet(resume_id=first["run_id"])
    ok = (first["documents"][FAIL_DOC]["status"] == "failed" and stub.calls == [FAIL_DOC]
          and record["rerun"] == [FAIL_DOC] and record["documents"][FAIL_DOC]["status"] == "ok"
          and record["failures"] == [])
    return ok, f"first status={first['documents'][FAIL_DOC]['status']} resume calls={stub.calls}"


def case_d_changed_rerun(state):
    tmp = sandbox()
    use(tmp, Stub())
    first, _, _ = run_quiet()
    path = tmp / "library" / CHANGE_DOC
    path.write_text(path.read_text() + "\nAdded line after the first run.\n")
    stub = Stub()
    use(tmp, stub)
    record, _, out = run_quiet(resume_id=first["run_id"])
    msg = f"{CHANGE_DOC}: changed since the first run: re-running" in out
    ok = first["documents"][CHANGE_DOC]["status"] == "ok" and stub.calls == [CHANGE_DOC] and msg
    return ok, f"resume calls={stub.calls} message printed={msg}"


def case_e_completed_zero_calls(state):
    tmp = sandbox()
    use(tmp, Stub())
    first, _, _ = run_quiet()
    stub = Stub()
    use(tmp, stub)
    record, _, out = run_quiet(resume_id=first["run_id"])
    said = "no model calls made" in out
    ok = stub.calls == [] and record["rerun"] == [] and len(record["skipped"]) == 10 and said
    return ok, f"calls={len(stub.calls)} skipped={len(record['skipped'])} says no calls={said}"


def case_f_same_as_uninterrupted(state):
    tmp = sandbox()
    use(tmp, Stub())
    straight, _, _ = run_quiet()
    same = comparable(straight) == comparable(state["resumed_record"])
    return same, f"documents equal={same} ({len(straight['documents'])} vs {len(state['resumed_record']['documents'])})"


def case_g_corrupted_manifest(state):
    tmp = sandbox()
    use(tmp, Stub())
    first, _, _ = run_quiet()
    manifest = tmp / "runs" / first["run_id"] / "manifest.json"
    manifest.write_text("{ this is not json")
    proc = subprocess.run([sys.executable, str(ROOT / "check_resume.py"), "--child", str(tmp),
                           "--resume", first["run_id"]], capture_output=True, text=True, timeout=60)
    still = manifest.exists() and manifest.read_text() == "{ this is not json"
    plain = "corrupted" in proc.stderr and "Traceback" not in proc.stderr
    missing = subprocess.run([sys.executable, str(ROOT / "check_resume.py"), "--child", str(tmp),
                              "--resume", "19990101-000000"], capture_output=True, text=True, timeout=60)
    ok = proc.returncode == 2 and plain and still and missing.returncode == 2 and "no manifest" in missing.stderr
    return ok, (f"exit={proc.returncode} plain error={plain} manifest kept unchanged={still} "
                f"missing-manifest exit={missing.returncode}; message={proc.stderr.strip()[:110]!r}")


def case_h_no_half_files(state):
    tmp = sandbox()
    child_crash(tmp, 3)
    folder = next(p for p in (tmp / "runs").iterdir() if p.is_dir())
    tmp_files = [p.name for p in folder.rglob("*") if p.name.endswith(".tmp")]
    bad = []
    for p in folder.rglob("*.json"):
        try:
            json.loads(p.read_text())
        except json.JSONDecodeError:
            bad.append(p.name)
    return not tmp_files and not bad, f"temp files left={tmp_files or 'none'} unreadable json={bad or 'none'}"


CASES = [
    ("(a) crash after 4 -> manifest 4 done, 6 pending, 4 doc files", case_a_crash_after_4),
    ("(b) resume after crash -> exactly 6 calls, 4 skipped, all 10 in result", case_b_resume_after_crash),
    ("(c) a failed document is the only one re-run", case_c_only_failed_rerun),
    ("(d) a changed document is re-run although marked ok", case_d_changed_rerun),
    ("(e) resuming a completed run makes 0 calls", case_e_completed_zero_calls),
    ("(f) crash + resume result equals an uninterrupted run", case_f_same_as_uninterrupted),
    ("(g) corrupted manifest -> exit 2, plain error, manifest kept", case_g_corrupted_manifest),
    ("(h) no half-written file after a crash", case_h_no_half_files),
]


def child(argv):
    """Child process: run doc_pass.main() against a sandbox with the stub (used for crash/exit tests)."""
    tmp = Path(argv[0])
    use(tmp, Stub())
    doc_pass.main(argv[1:])


def main():
    state, failures = {}, 0
    for label, fn in CASES:
        try:
            ok, reason = fn(state)
        except Exception as e:
            ok, reason = False, f"crashed: {type(e).__name__}: {e}"
        failures += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {label}  [{reason}]")
    print(f"\n{len(CASES) - failures}/{len(CASES)} passed (stub call_document, no model calls)")
    for tmp in SANDBOXES:
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--child":
        child(sys.argv[2:])
    else:
        main()
