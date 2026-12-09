#!/usr/bin/env python3
"""Per-document pass: one `claude -p` call per carrier document in library/, run in parallel.

Usage: python3 doc_pass.py                 (new run: runs/<run_id>/ with manifest.json and docs/)
       python3 doc_pass.py --resume RUN_ID  (finish a run: skip done + unchanged documents)

Each call sees exactly ONE document. Settings match helper.py file mode. The rule text is
reused from helper.py (helper.RULES), not copied. Topics a document does not cover produce no
finding at all: gaps are found later by code, not by this pass.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import helper

# Where documents are read from and runs are written to. Tests point these at a temp folder.
LIBRARY_DIR = helper.LIBRARY
RUNS_DIR = helper.RUNS

CARRIERS = helper.CARRIERS
DOC_TYPES = ("rates", "contract", "performance", "brochure")

HEADER = """You are a research assistant extracting facts from ONE freight carrier document.
You know NOTHING except the document below, which is marked with its file name.
You are shown ONE document. Do not compare it with any other document and do not mention any other carrier or document.
"""

# Doc-pass-only rule; everything else comes from helper.RULES.
ONLY_THIS_DOCUMENT = """Return findings ONLY for topics this document states. For a topic this document does not
   cover, return NOTHING: no finding with a null value. Gaps are found later, not by you."""

DOC_RULES = [
    helper.RULES["only_stated"],
    ONLY_THIS_DOCUMENT,
    helper.RULES["one_per_claim"],
    helper.RULES["term_and_remedy"],
    helper.RULES["claim_figure_under_topic"],
    helper.RULES["period_not_issue_date"],
    helper.RULES["period_only_perf"],
    helper.RULES["document_date_separate"],
    helper.RULES["effective_date_contract_only"],
]


def library_documents():
    """File names of the 10 carrier documents only: <carrier>_<type>.txt in library/."""
    names = []
    for p in sorted(LIBRARY_DIR.iterdir()):
        carrier, _, doc_type = p.stem.partition("_")
        if p.is_file() and p.suffix == ".txt" and carrier in CARRIERS and doc_type in DOC_TYPES:
            names.append(p.name)
    return names


def build_prompt(name, text, correction=None):
    prompt = (HEADER + f"\nTopics to look for:\n{helper.topics_text()}\n\n" + helper.FIELDS + "\nRules:\n"
              + "\n".join(f"{i}. {r}" for i, r in enumerate(DOC_RULES, 1)) + "\n"
              + f'\nDOCUMENT:\n<document file="{name}">\n{text}\n</document>\n')
    if correction:
        prompt += correction
    return prompt


def correction_text(error, bad_output):
    """Appended to the prompt for the single validation retry: the exact error and the bad output."""
    return ("\nYOUR PREVIOUS ANSWER WAS REJECTED.\n"
            f"Error: {error}\n"
            f"Your previous output was:\n<previous_output>\n{bad_output[:3000]}\n</previous_output>\n"
            "Return a corrected answer that matches the required findings schema exactly.\n")


# ---------------------------------------------------------------------------
# The one model call. Tests replace this function with a stub (no model, no cost).
# It returns a raw result: returncode, stdout, stderr, timed_out, prompt.
# ---------------------------------------------------------------------------

_fault_lock = threading.Lock()
_fault_calls = {}


def _fault_items():
    """Testing seam: parse FAULT_INJECT. The ONLY place the variable is read. Empty when unset.
    Items: "file:kind[:n]" (per-document faults) and "crash_after:N" (stop the process)."""
    spec = os.environ.get("FAULT_INJECT")
    return [item.strip().split(":") for item in spec.split(",") if item.strip()] if spec else []


def _crash_after_check(finished_count):
    """Testing seam: with FAULT_INJECT "crash_after:N", stop the process abruptly once N documents
    have finished and been saved. Does nothing when the variable is not set."""
    for parts in _fault_items():
        if parts[0] == "crash_after" and len(parts) == 2 and finished_count >= int(parts[1]):
            sys.stdout.flush()
            os._exit(17)


def _injected_fault(file_name):
    """Testing seam: "file:kind[:n]" makes the first n calls for that file fail (inside call_document)."""
    for parts in _fault_items():
        if len(parts) < 2 or parts[0] != file_name:
            continue
        kind = parts[1]
        n = int(parts[2]) if len(parts) > 2 else (10 ** 9 if kind in ("permission", "missing_file") else 1)
        with _fault_lock:
            seen = _fault_calls.get(file_name, 0)
            _fault_calls[file_name] = seen + 1
        return kind if seen < n else None
    return None


def call_document(file_name, text, correction=None):
    prompt = build_prompt(file_name, text, correction)
    fault = _injected_fault(file_name)
    if fault == "missing_file":
        raise FileNotFoundError(f"{file_name} is missing (injected fault)")
    if fault == "timeout":
        return {"returncode": None, "stdout": "", "stderr": "", "timed_out": True, "prompt": prompt, "injected": True}
    if fault == "empty_output":
        return {"returncode": 0, "stdout": "", "stderr": "", "timed_out": False, "prompt": prompt}
    if fault == "permission":
        out = json.dumps({"type": "result", "is_error": True, "result": "Permission denied: the request was refused "
                          "(injected fault)", "permission_denials": [{"tool_name": "injected"}]})
        return {"returncode": 1, "stdout": out, "stderr": "", "timed_out": False, "prompt": prompt}
    if fault == "bad_json":
        return {"returncode": 0, "stdout": '{"findings": [{"topic": "base rate per mile", "value": ',
                "stderr": "", "timed_out": False, "prompt": prompt}

    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    cmd = ["claude", "-p", "--tools", "", "--output-format", "json", "--json-schema", json.dumps(helper.SCHEMA)]
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, env=env, timeout=CALL_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {"returncode": None, "stdout": "", "stderr": "", "timed_out": True, "prompt": prompt}
    return {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr,
            "timed_out": False, "prompt": prompt}


# ---------------------------------------------------------------------------
# Classification and retry policy (all in code).
# ---------------------------------------------------------------------------

CALL_TIMEOUT = 600
TRANSIENT_WAITS = [1, 3]      # seconds before retry 1 and retry 2
MAX_TRANSIENT_RETRIES = 2
MAX_VALIDATION_RETRIES = 1
RETRYABLE = {"transient": True, "validation": True, "permission": False, "business": False, "unverified": False}
SLEEP = time.sleep            # replaced in tests
PERMISSION_WORDS = ("permission", "denied", "refused", "not allowed")


class Failure(Exception):
    def __init__(self, category, message, bad_output=""):
        super().__init__(message)
        self.category, self.message, self.bad_output = category, message, bad_output


def schema_error(structured):
    """Plain-words reason the output does not match the findings schema, or None."""
    if not isinstance(structured, dict) or not isinstance(structured.get("findings"), list):
        return 'output must be an object with a "findings" list'
    required = helper.SCHEMA["properties"]["findings"]["items"]["required"]
    for i, f in enumerate(structured["findings"]):
        if not isinstance(f, dict):
            return f"finding {i} is not an object"
        missing = [k for k in required if k not in f]
        if missing:
            return f"finding {i} is missing {missing}"
        if not isinstance(f["topic"], str):
            return f"finding {i}: topic must be a string"
        bad = [k for k in required[1:] if f[k] is not None and not isinstance(f[k], str)]
        if bad:
            return f"finding {i}: {bad} must be strings or null"
    return None


def classify(raw):
    """Turn one raw call result into (findings, claude_result) or raise Failure."""
    if raw.get("timed_out"):
        raise Failure("transient", "the model call timed out (injected fault)" if raw.get("injected")
                      else f"the model call timed out after {CALL_TIMEOUT}s")
    rc, out, err = raw.get("returncode"), raw.get("stdout") or "", raw.get("stderr") or ""
    if rc is not None and rc < 0:
        raise Failure("transient", f"the model process was killed (signal {-rc})")
    if not out.strip():
        if rc and any(w in err.lower() for w in PERMISSION_WORDS):
            raise Failure("permission", f"the call was refused: {err.strip()[:300]}")
        raise Failure("transient", "the model returned empty output"
                      + (f" (exit {rc}: {err.strip()[:200]})" if rc else ""))
    try:
        result = json.loads(out)
    except json.JSONDecodeError as e:
        raise Failure("validation", f"the output is not valid JSON ({e})", out)
    if not isinstance(result, dict):
        raise Failure("validation", "the output is not a JSON object", out)
    text = str(result.get("result") or "")
    if result.get("permission_denials") or (result.get("is_error") and any(w in text.lower() for w in PERMISSION_WORDS)):
        raise Failure("permission", f"the call was refused or a tool was denied: {text[:300]}")
    if result.get("is_error") or rc:
        raise Failure("transient", f"the model call failed (exit {rc}, {result.get('subtype')}): {text[:300]}")
    structured = result.get("structured_output")
    if structured is None:
        raise Failure("validation", "the output has no structured_output", out)
    problem = schema_error(structured)
    if problem:
        raise Failure("validation", f"the output does not match the findings schema: {problem}",
                      json.dumps(structured))
    return structured["findings"], result


def run_one(name):
    """Process one document with the retry policy. Never raises: failures become records."""
    started = time.monotonic()
    attempts, transient_retries, validation_retries = 0, 0, 0
    correction, cost, history = None, 0.0, []
    base = {"findings": [], "warnings": [], "cost_usd": None, "seconds": None, "turns": None}

    def failed(stage, category, message, partial=None, **extra):
        return {"document": name, "stage": stage, "category": category, "retryable": RETRYABLE[category],
                "attempts": attempts, "message": message, "partial": partial or [], **extra}

    try:
        text = (LIBRARY_DIR / name).read_text(encoding="utf-8")
        if not text.strip():
            raise Failure("business", f"{name} is empty")
    except Failure as f:
        rec = failed("model_call", "business", f.message)
        return name, {**base, "status": "failed", "error": f.message, "attempts": 0, "failure": rec}
    except (OSError, UnicodeDecodeError) as e:
        rec = failed("model_call", "business", f"{name} could not be read ({type(e).__name__}: {e})")
        return name, {**base, "status": "failed", "error": rec["message"], "attempts": 0, "failure": rec}

    while True:
        attempts += 1
        try:
            raw = call_document(name, text, correction)
            raw_findings, result = classify(raw)
            cost += result.get("total_cost_usd") or 0
            break
        except FileNotFoundError as e:
            fail = Failure("business", f"{name} is missing ({e})")
        except (OSError, UnicodeDecodeError) as e:
            fail = Failure("business", f"{name} could not be read ({type(e).__name__}: {e})")
        except Failure as f:
            fail = f
        history.append({"attempt": attempts, "category": fail.category, "message": fail.message})
        if fail.category == "transient" and transient_retries < MAX_TRANSIENT_RETRIES:
            SLEEP(TRANSIENT_WAITS[transient_retries])
            transient_retries += 1
            continue
        if fail.category == "validation" and validation_retries < MAX_VALIDATION_RETRIES:
            correction = correction_text(fail.message, fail.bad_output)
            validation_retries += 1
            continue
        rec = failed("model_call", fail.category, fail.message)
        return name, {**base, "status": "failed", "error": fail.message, "attempts": attempts,
                      "retry_history": history,
                      "cost_usd": round(cost, 4) or None, "seconds": round(time.monotonic() - started, 1),
                      "failure": rec}

    # The pass must not return gaps; any null-value finding is dropped here and counted.
    findings = [f for f in raw_findings if f.get("value") is not None]
    dropped = len(raw_findings) - len(findings)
    # Same two code checks as helper.py: evidence verbatim, period_covered present in the source.
    warnings = helper.verify(findings, {name: text})
    kept = [f for f in findings if f.get("verified") is not False]
    removed = [f for f in findings if f.get("verified") is False]
    meta = helper._meta(result)
    meta["cost_usd"] = round(cost, 4) if attempts > 1 else meta["cost_usd"]
    doc = {"findings": kept, "warnings": warnings, "dropped_null_findings": dropped, **meta,
           "status": "ok" if attempts == 1 else "retried_ok", "attempts": attempts}
    if history:
        doc["retry_history"] = history
    if removed:
        names = "; ".join(f"[{f['topic']}] {f['value']!r}" for f in removed)
        doc["failure"] = failed(
            "verification", "unverified",
            f"{len(removed)} finding(s) failed the quote/period check and were removed: {names}",
            partial=kept,
            removed=[{"topic": f["topic"], "value": f["value"], "evidence": f.get("evidence"),
                      "period_covered": f.get("period_covered"), "partial": False} for f in removed])
    return name, doc


def print_table(findings):
    rows = [(f["topic"], str(f["value"]), str(f.get("period_covered"))) for f in findings]
    headers = ("topic", "value", "period_covered")
    if not rows:
        print("  (no findings)")
        return
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    print("  " + "  ".join(h.ljust(w) for h, w in zip(headers, widths)))
    print("  " + "-" * (sum(widths) + 2 * (len(widths) - 1)))
    for r in rows:
        print("  " + "  ".join(c.ljust(w) for c, w in zip(r, widths)))


# ---------------------------------------------------------------------------
# Manifest and resume.
# ---------------------------------------------------------------------------

DONE = ("ok", "retried_ok")


class ManifestError(Exception):
    """A manifest that is missing or unreadable. Reported in plain words, exit code 2."""


def now():
    return datetime.now().isoformat(timespec="seconds")


def sha256_of(name):
    try:
        return hashlib.sha256((LIBRARY_DIR / name).read_bytes()).hexdigest()
    except OSError:
        return None


def atomic_write_json(path, data):
    """Write to a temporary file in the same folder, flush to disk, then rename over the target."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def run_dir(run_id):
    return RUNS_DIR / run_id


def load_manifest(run_id):
    path = run_dir(run_id) / "manifest.json"
    if not path.exists():
        raise ManifestError(f"Cannot resume run {run_id}: there is no manifest at {path}. "
                            f"Check the run id, or start a new run with: python3 doc_pass.py")
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ManifestError(f"Cannot resume run {run_id}: the manifest at {path} is corrupted and cannot be "
                            f"read ({type(e).__name__}: {e}). It has not been changed or deleted. "
                            f"Inspect or restore it, or start a new run with: python3 doc_pass.py")
    ok = (isinstance(m, dict) and m.get("run_id") == run_id and isinstance(m.get("library"), dict)
          and isinstance(m.get("documents"), dict)
          and all(isinstance(d, dict) and d.get("status") in ("pending", "ok", "retried_ok", "failed")
                  for d in m["documents"].values()))
    if not ok:
        raise ManifestError(f"Cannot resume run {run_id}: the manifest at {path} is corrupted (it is valid JSON "
                            f"but missing run_id, library or documents, or has an unknown status). It has not "
                            f"been changed or deleted. Start a new run with: python3 doc_pass.py")
    return m


def load_saved_result(run_id, entry):
    try:
        return json.loads((run_dir(run_id) / entry["result_path"]).read_text(encoding="utf-8"))["result"]
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None


def run(save=True, resume_id=None):
    """Run (or resume) the per-document pass. Returns (record, path of the final docpass JSON).
    save=False: no files at all (used by tests of the retry logic)."""
    with _fault_lock:
        _fault_calls.clear()
    library = library_documents()
    if len(library) != 10:
        print(f"note: expected 10 carrier documents, found {len(library)}", file=sys.stderr)

    skipped, to_run = [], list(library)
    if resume_id:
        run_id = resume_id
        manifest = load_manifest(run_id)
        part = len(manifest.get("parts", []))
        to_run = []
        for name in sorted(set(library) | set(manifest["documents"])):
            entry = manifest["documents"].get(name)
            current = sha256_of(name)
            if entry and entry["status"] in DONE and current == manifest["library"].get(name):
                if load_saved_result(run_id, entry) is not None:
                    skipped.append(name)
                    continue
                print(f"{name}: saved result missing or unreadable: re-running")
            elif entry and entry["status"] in DONE:
                print(f"{name}: changed since the first run: re-running")
            to_run.append(name)
        for name in to_run:
            manifest["library"][name] = sha256_of(name)
            manifest["documents"][name] = {**manifest["documents"].get(name, {}), "status": "pending",
                                           "finished": None}
        manifest.setdefault("parts", []).append({"kind": "resume", "started": now(),
                                                 "skipped": skipped, "rerun": to_run})
        if not to_run:
            print(f"nothing to re-run: all {len(skipped)} documents are done and unchanged; no model calls made")
    else:
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        part = 0
        manifest = {
            "run_id": run_id, "started": now(),
            "library": {name: sha256_of(name) for name in library},
            "documents": {name: {"status": "pending", "attempts": 0, "finished": None, "result_path": None,
                                 "failure": None, "part": None} for name in library},
            "parts": [{"kind": "initial", "started": now()}],
        }

    folder = run_dir(run_id)
    if save:
        (folder / "docs").mkdir(parents=True, exist_ok=True)
        atomic_write_json(folder / "manifest.json", manifest)

    lock, finished = threading.Lock(), [0]
    fresh = {}

    def process(name):
        _, doc = run_one(name)
        with lock:
            fresh[name] = doc
            if save:
                rel = f"docs/{name}.json"
                atomic_write_json(folder / rel, {"file_name": name, "sha256": manifest["library"].get(name),
                                                 "status": doc["status"], "attempts": doc.get("attempts"),
                                                 "result": doc})
                manifest["documents"][name] = {
                    "status": doc["status"], "attempts": doc.get("attempts"), "finished": now(),
                    "result_path": rel, "failure": doc.get("failure"), "part": part}
                atomic_write_json(folder / "manifest.json", manifest)
            finished[0] += 1
            _crash_after_check(finished[0])

    start = time.monotonic()
    if to_run:
        with ThreadPoolExecutor(max_workers=len(to_run)) as pool:
            list(pool.map(process, to_run))
    wall = round(time.monotonic() - start, 1)

    # Final record: built from the saved per-document results (or the fresh ones when not saving).
    results = {}
    for name in library:
        if name in fresh:
            doc = fresh[name]
        else:
            doc = load_saved_result(run_id, manifest["documents"][name])
        results[name] = json.loads(json.dumps(doc))  # copy: failures are popped below
    failures = [r.pop("failure") for r in results.values() if r.get("failure")]
    for r in results.values():
        r.pop("failure", None)
    total_cost = sum(r.get("cost_usd") or 0 for r in results.values())
    parts = []
    for i, info in enumerate(manifest["parts"]):
        names = [n for n, d in manifest["documents"].items() if d.get("part") == i]
        parts.append({"kind": info["kind"], "documents": len(names),
                      "cost_usd": round(sum(results[n].get("cost_usd") or 0 for n in names if n in results), 4)})
    record = {
        "timestamp": run_id,
        "run_id": run_id,
        "documents": results,
        "failures": failures,
        "total_cost_usd": round(total_cost, 4),
        "sum_call_seconds": round(sum(r.get("seconds") or 0 for r in results.values()), 1),
        "wall_seconds": wall,
        "parts": parts,
    }
    if resume_id:
        record.update({"resumed_from": run_id, "skipped": skipped, "rerun": to_run, "model_calls": bool(to_run)})
    out = None
    if save:
        RUNS_DIR.mkdir(exist_ok=True)
        out = RUNS_DIR / f"{run_id}-docpass.json"
        atomic_write_json(out, record)
    return record, out


def main(argv=None):
    parser = argparse.ArgumentParser(description="Per-document pass over library/")
    parser.add_argument("--resume", metavar="RUN_ID", help="resume runs/RUN_ID/ using its manifest")
    args = parser.parse_args(argv)
    try:
        record, out = run(resume_id=args.resume)
    except ManifestError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    results = record["documents"]
    docs = list(results)
    total_cost, wall = record["total_cost_usd"], record["wall_seconds"]
    for name in docs:
        r = results[name]
        cost = f"${r['cost_usd']:.4f}" if r.get("cost_usd") is not None else "n/a"
        print(f"=== {name}  ({len(r['findings'])} findings, {cost}, {r.get('seconds')}s)")
        if r.get("status") == "failed":
            print(f"  FAILED: {r['error']}")
        elif r.get("status") == "retried_ok":
            print(f"  note: succeeded after {r['attempts']} attempts")
        print_table(r["findings"])
        if r.get("dropped_null_findings"):
            print(f"  note: dropped {r['dropped_null_findings']} null-value finding(s) the model returned")
        for w in r["warnings"]:
            print(f"  WARNING: {w}")
        print()

    print("Totals per document:")
    for name in docs:
        print(f"  {name:<26} {len(results[name]['findings']):>3} findings   warnings: {len(results[name]['warnings'])}")
    n = sum(len(r["findings"]) for r in results.values())
    w = sum(len(r["warnings"]) for r in results.values())
    print(f"  {'TOTAL':<26} {n:>3} findings   warnings: {w}")
    print(f"Cost: ${total_cost:.4f}   wall time: {wall}s   sum of call times: {record['sum_call_seconds']}s")
    if "resumed_from" in record:
        print(f"Resumed run {record['resumed_from']}: skipped {len(record['skipped'])} "
              f"{record['skipped']}, re-ran {len(record['rerun'])} {record['rerun']}"
              + ("" if record["model_calls"] else " (no model calls made)"))
        print("Cost by part: " + ", ".join(f"{p['kind']} {p['documents']} docs ${p['cost_usd']:.4f}"
                                           for p in record["parts"]))
    print(f"Saved {out.relative_to(helper.ROOT) if out.is_relative_to(helper.ROOT) else out}")
    failed = [n for n in docs if results[n].get("status") == "failed"]
    if not record["failures"]:
        print("no failures")
    else:
        others = [f"{f['document']} ({f['category']})" for f in record["failures"] if f["document"] not in failed]
        print(f"failed documents: {', '.join(failed) or 'none'}"
              + (f"; other failure records: {', '.join(others)}" if others else ""))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
