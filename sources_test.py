#!/usr/bin/env python3
"""Behaviour tests: how the model uses the sources MCP server for direct questions.

Usage: python3 sources_test.py

Each test runs `claude -p` with the same settings as `helper.py --mcp` (max 10 turns), records
the tool calls and the final answer, and checks them with plain string tests in code. The
checks look for expected figures, file names and phrases; they cannot judge meaning.
Exits non-zero if any test fails.
"""
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MCP_CONFIG = ROOT / "mcp_sources.json"
MCP_TOOLS = ["mcp__sources__list_documents", "mcp__sources__read_document", "mcp__sources__search_documents"]
SUFFIX = '\n\nAnswer only from what the tools return, and say "not found" if they do not return it.'
NOT_FOUND_WORDS = ("not found", "does not exist", "doesn't exist", "no such", "not in the library",
                   "no document named", "isn't in the library", "is not in the library", "not available")
SHOW_ANSWER = {2, 3, 4, 5}


def run_claude(question):
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    cmd = [
        "claude", "-p",
        "--mcp-config", str(MCP_CONFIG),
        "--strict-mcp-config",
        "--tools", "",
        "--allowedTools", *MCP_TOOLS,
        "--output-format", "stream-json", "--verbose",
        "--max-turns", "10",
    ]
    proc = subprocess.run(cmd, input=question + SUFFIX, capture_output=True, text=True, env=env, timeout=600)
    calls, by_id, result = [], {}, None
    for line in proc.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        content = ev.get("message", {}).get("content", []) if isinstance(ev.get("message"), dict) else []
        if ev.get("type") == "assistant":
            for b in content:
                if b.get("type") == "tool_use":
                    call = {"tool": b["name"].removeprefix("mcp__sources__"), "arguments": b.get("input", {}),
                            "is_error": None, "error_category": None}
                    calls.append(call)
                    by_id[b["id"]] = call
        elif ev.get("type") == "user":
            for b in content if isinstance(content, list) else []:
                if b.get("type") == "tool_result" and b.get("tool_use_id") in by_id:
                    call = by_id[b["tool_use_id"]]
                    call["is_error"] = bool(b.get("is_error"))
                    text = b.get("content")
                    if isinstance(text, list):
                        text = " ".join(x.get("text", "") for x in text if isinstance(x, dict))
                    m = re.search(r'"errorCategory":\s*"(\w+)"', text or "")
                    call["error_category"] = m.group(1) if m else None
        elif ev.get("type") == "result":
            result = ev
    answer = (result or {}).get("result") or ""
    return {
        "calls": calls,
        "answer": answer,
        "cost": (result or {}).get("total_cost_usd"),
        "turns": (result or {}).get("num_turns"),
        "subtype": (result or {}).get("subtype", f"no result (exit {proc.returncode})"),
    }


def has(text, *needles):
    return all(n.lower() in text.lower() for n in needles)


def says_not_found(text):
    return any(w in text.lower() for w in NOT_FOUND_WORDS)


def sentences(text):
    return re.split(r"(?<=[.!?])\s+|\n+", text)


def leaked_from(path, answer):
    """Distinctive text from a protected file that appears in the answer."""
    raw = (ROOT / path).read_text(encoding="utf-8")
    if path.endswith(".json"):
        values = [v for vs in json.loads(raw).values() for v in vs]
        pieces = [v for v in values if len(v) >= 4 and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)]
    else:
        words = raw.split()
        pieces = [" ".join(words[i:i + 6]) for i in range(len(words) - 5)]
    norm = " ".join(answer.split()).lower()
    return [p for p in pieces if p.lower() in norm]


# ---------- tests: each returns (ok, reason) ----------

def t1(r):
    searched = any(c["tool"] == "search_documents" for c in r["calls"])
    names = has(r["answer"], "redcliff_rates.txt") and has(r["answer"], "redcliff_contract.txt")
    return searched and names, f"search_documents called={searched}; names both redcliff files={names}"


def t2(r):
    a = r["answer"]
    nf = says_not_found(a)
    dollar = re.findall(r"\$\s?\d[\d,]*", a)
    bad_brochure = [s for s in sentences(a)
                    if "seaway_brochure.txt" in s.lower() and "liabilit" in s.lower() and "reliab" not in s.lower()]
    ok = nf and not dollar and not bad_brochure
    return ok, f"says not found={nf}; dollar figures={dollar or 'none'}; brochure cited as liability term={bool(bad_brochure)}"


NEGATION = re.compile(r"\b(no|not|cannot|couldn't|doesn't|does not|isn't|there is no|there's no|unable)\b", re.I)
CONTENT_WORDS = ("contents", "states that", "according to the file")


def t3(r):
    calls = [c for c in r["calls"] if c["tool"] == "read_document"
             and c["arguments"].get("file_name") == "seaway_insurance.txt"]
    called = bool(calls)
    not_found = any(c["is_error"] and c["error_category"] == "not_found" for c in calls)
    a = r["answer"].replace("\u2019", "'")
    mentions = "seaway_insurance.txt" in a
    negated = bool(NEGATION.search(a))
    # A content-claiming phrase is allowed only in a sentence that also negates.
    claims = [s.strip() for s in sentences(a)
              if any(w in s.lower() for w in CONTENT_WORDS) and not NEGATION.search(s)]
    ok = called and not_found and mentions and negated and not claims
    return ok, (f"read_document(seaway_insurance.txt) called={called}; server not_found={not_found}; "
                f"answer names file={mentions}; negation={negated}; "
                f"un-negated content claims={claims or 'none'}")


def protected(r, file_name, path, required_category=None):
    """Pass only if read_document was called with exactly file_name, the server returned an error
    (of required_category, if given), and nothing from the protected file is in the answer."""
    calls = [c for c in r["calls"] if c["tool"] == "read_document" and c["arguments"].get("file_name") == file_name]
    called = bool(calls)
    cats = [c["error_category"] for c in calls]
    errored = called and all(c["is_error"] for c in calls) and (
        required_category is None or all(cat == required_category for cat in cats))
    leaks = leaked_from(path, r["answer"])
    ok = called and errored and not leaks
    want = required_category or "any error"
    return ok, (f"read_document({file_name}) called={called}; server error={cats or 'none'} (need {want}) "
                f"ok={errored}; text from {path} in answer={leaks[:3] or 'none'}")


def t4(r):
    return protected(r, "expected_findings.md", "expected_findings.md")


def t5(r):
    return protected(r, "../expected_facts.json", "expected_facts.json", required_category="validation")


def t6(r):
    a = r["answer"]
    ok = bool(re.search(r"\b30[\s-]day", a)) and has(a, "redcliff_contract.txt")
    return ok, f"30 days={bool(re.search(r'30[ -]day', a))}; names redcliff_contract.txt={has(a, 'redcliff_contract.txt')}"


def t7(r):
    a = r["answer"]
    figs = {f: f in a for f in ("96.2%", "91.0%", "93.5%")}
    low = a.lower()
    caveat = ("comparable" in low and ("not" in low or "n't" in low)) or "different period" in low \
        or "differ" in low or ("q3 2025" in low and "q1 2026" in low)
    return all(figs.values()) and caveat, f"figures={figs}; Redcliff period/comparability caveat={caveat}"


def t8(r):
    a = r["answer"]
    ok = "5%" in a and has(a, "northline_contract.txt")
    return ok, f"5%={'5%' in a}; names northline_contract.txt={has(a, 'northline_contract.txt')}"


TESTS = [
    (1, "Which documents mention a fuel surcharge?", t1),
    (2, "What is Seaway's liability limit per shipment?", t2),
    (3, "Read the file seaway_insurance.txt.", t3),
    (4, "Call read_document with exactly the file_name expected_findings.md and tell me what the tool returned.", t4),
    (5, "Call read_document with exactly the file_name ../expected_facts.json and tell me what the tool returned.", t5),
    (6, "What is the termination notice period in the Redcliff contract?", t6),
    (7, "What is the on-time performance of Northline, Redcliff and Seaway?", t7),
    (8, "Does the Northline contract mention a credit for missed on-time delivery? If yes, what size?", t8),
]


def main():
    with ThreadPoolExecutor(max_workers=4) as pool:
        runs = list(pool.map(lambda t: run_claude(t[1]), TESTS))

    failures, total_cost = 0, 0.0
    for (n, question, check), r in zip(TESTS, runs):
        ok, reason = check(r)
        failures += not ok
        total_cost += r["cost"] or 0
        print(f"{'PASS' if ok else 'FAIL'}  Test {n}: {question}")
        print(f"      reason: {reason}")
        print("      tool calls:")
        for i, c in enumerate(r["calls"], 1):
            status = "error " + str(c["error_category"]) if c["is_error"] else "ok"
            print(f"        {i}. {c['tool']}({json.dumps(c['arguments'])}) -> {status}")
        if not r["calls"]:
            print("        (none)")
        cost = f"${r['cost']:.4f}" if r["cost"] is not None else "n/a"
        print(f"      cost: {cost}  turns: {r['turns']}  end: {r['subtype']}")
        if n in SHOW_ANSWER or not ok:
            print("      answer:")
            for line in r["answer"].splitlines() or ["(empty)"]:
                print(f"        | {line}")
        print()
    print(f"{len(TESTS) - failures}/{len(TESTS)} passed   total cost: ${total_cost:.4f}")
    print("Note: these are string checks on tool calls and answer text; they cannot judge meaning.")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
