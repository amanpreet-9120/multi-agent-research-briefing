#!/usr/bin/env python3
"""Per-document pass: one `claude -p` call per carrier document in library/, run in parallel.

Usage: python3 doc_pass.py

Each call sees exactly ONE document. Settings match helper.py file mode. The rule text is
reused from helper.py (helper.RULES), not copied. Topics a document does not cover produce no
finding at all: gaps are found later by code, not by this pass.
"""
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import helper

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
    for p in sorted(helper.LIBRARY.iterdir()):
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


def _injected_fault(file_name):
    """Testing seam: FAULT_INJECT="file:kind[:n],..." makes the first n calls for that file fail.
    Read ONLY here, inside call_document. Does nothing when the variable is not set."""
    spec = os.environ.get("FAULT_INJECT")
    if not spec:
        return None
    for item in spec.split(","):
        parts = item.strip().split(":")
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
        text = (helper.LIBRARY / name).read_text(encoding="utf-8")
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


def run(save=True):
    """Run the per-document pass; save runs/<ts>-docpass.json unless save=False. Returns (record, path)."""
    with _fault_lock:
        _fault_calls.clear()
    docs = library_documents()
    if len(docs) != 10:
        print(f"note: expected 10 carrier documents, found {len(docs)}", file=sys.stderr)
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=max(1, len(docs))) as pool:
        results = dict(pool.map(run_one, docs))
    wall = round(time.monotonic() - start, 1)

    failures = [r.pop("failure") for r in results.values() if "failure" in r]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    total_cost = sum(r.get("cost_usd") or 0 for r in results.values())
    record = {
        "timestamp": stamp,
        "documents": results,
        "failures": failures,
        "total_cost_usd": round(total_cost, 4),
        "sum_call_seconds": round(sum(r.get("seconds") or 0 for r in results.values()), 1),
        "wall_seconds": wall,
    }
    out = None
    if save:
        helper.RUNS.mkdir(exist_ok=True)
        out = helper.RUNS / f"{stamp}-docpass.json"
        out.write_text(json.dumps(record, indent=2))
    return record, out


def main():
    record, out = run()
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
    print(f"Saved {out.relative_to(helper.ROOT)}")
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
