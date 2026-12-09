#!/usr/bin/env python3
"""Research helper: reads ONE carrier's documents from library/ and returns findings.

Usage: python3 helper.py <carrier> [--mcp]   (carrier: northline, redcliff, seaway)

Default (file) mode puts the documents in the prompt. --mcp mode gives the model only the
sources MCP server (mcp_sources.json) and it must fetch the documents through its tools.

The model (`claude -p`) sees only the carrier's documents, passed in the prompt.
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "library"
RUNS = ROOT / "runs"
CARRIERS = ("northline", "redcliff", "seaway")

# One-line definition per topic; shown to the model in every prompt (helper file/--mcp mode, doc_pass).
TOPIC_DEFINITIONS = {
    "base rate per mile": "the per-mile linehaul rate; only from rate sheets, unless a contract states it.",
    "fuel surcharge": "the fuel surcharge rate; from rate sheets, and also from a contract wherever the "
                      "contract itself states a fuel surcharge.",
    "liftgate fee": "the charge for liftgate service; only from rate sheets, unless a contract states it.",
    "contract term": "how long the agreement runs; only from contracts.",
    "contract effective date": "the date the contract takes effect; ONLY from a contract.",
    "rate schedule effective date": "the date a rate sheet takes effect; only from rate sheets.",
    "termination notice": "the notice needed to end the contract; only from contracts.",
    "liability limit per shipment": "the carrier's maximum liability for loss or damage per shipment; only from contracts.",
    "on-time guarantee": "the contractual on-time commitment and any remedy if it is missed; only from contracts.",
    "on-time performance": "the actual measured on-time result; only from performance reports, plus brochure "
                           "claims (value marked as a marketing claim).",
    "damage rate": "the actual measured damage result; only from performance reports, plus brochure claims "
                   "(value marked as a marketing claim).",
    "performance period": "the period a performance figure covers (for example Q1 2026); ONLY from a performance "
                          "report. A reporting schedule or frequency (for example \"report within 15 days after "
                          "each quarter\") is NOT a performance period.",
    "reporting schedule": "how often and when performance reports are delivered; from contracts.",
    "marketing claims": "promotional statements; from brochures.",
}
TOPICS = list(TOPIC_DEFINITIONS)


def topics_text():
    """The topic list for prompts: one line per topic with its definition."""
    return "\n".join(f"- {t}: {d}" for t, d in TOPIC_DEFINITIONS.items())


SCHEMA = {
    "type": "object",
    "properties": {
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "value": {"type": ["string", "null"]},
                    "evidence": {"type": ["string", "null"]},
                    "source_file": {"type": ["string", "null"]},
                    "document_date": {"type": ["string", "null"]},
                    "period_covered": {"type": ["string", "null"]},
                },
                "required": ["topic", "value", "evidence", "source_file", "document_date", "period_covered"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}

FILE_HEADER = """You are a research assistant extracting facts about one freight carrier.
You know NOTHING except the documents below. Each document is marked with its file name.
"""

MCP_HEADER = """You are a research assistant extracting facts about ONE freight carrier: {carrier}.
You know NOTHING about this carrier except what you read through the "sources" tools.
The documents are NOT in this prompt. Use list_documents (with carrier "{carrier}") to find
which documents exist, then read_document and/or search_documents to fetch what you need.
Only use documents whose carrier is "{carrier}". Read every one of them before answering.
"""

FIELDS = """For each finding return: topic, value, evidence, source_file, document_date, period_covered.
- evidence: an EXACT quote copied character-for-character from the document (no paraphrase, no ellipsis).
- source_file: the file name the quote comes from.
- document_date: the date printed in that document, exactly as written, or null if the document is undated.
- period_covered: the period the figure covers, written exactly as the document states it
  (for example "Q1 2026 (January to March)"), or null.
"""

# Rule texts by name, so other passes (doc_pass.py) can reuse a subset. Numbers are added in order.
RULES = {
    "only_stated": "Use only what the documents state. Never fill a gap from general knowledge or assumptions.",
    "keep_both": """If the same topic appears in two documents with different values, return BOTH as separate
   findings. Do not choose between them or reconcile them.""",
    "null_for_gaps": """If a topic is not stated in any document, return one finding for it with value null,
   evidence null, source_file null and document_date null.""",
    "one_per_claim": 'For "marketing claims", return one finding per distinct promotional claim you find.',
    "term_and_remedy": """A term and its remedy in the same clause (for example an on-time guarantee and the credit paid
   if it is missed) go in ONE finding, not two: put both in the value, and quote the clause as evidence.""",
    "claim_figure_under_topic": """If a marketing claim states a figure for one of the topics above (for example an on-time
   percentage), return it under "marketing claims" AND as a separate finding under that topic.""",
    "period_not_issue_date": """period_covered is the period the figure COVERS, not the date the document was issued or signed.
   Never work it out from the issue date or any other date.""",
    "period_only_perf": """Only performance figures (on-time performance, damage rate) and marketing figures get a
   period_covered. Rates and contract terms always have period_covered null. If the document states
   no period for the figure, period_covered is null. Do not guess a period for a marketing claim.""",
    "document_date_separate": "Keep document_date as the date printed on the document; it is separate from period_covered.",
    "effective_date_contract_only": """"contract effective date" comes ONLY from a contract document. A rate schedule's own effective
   date is not a contract effective date: never return it under "contract effective date"; return it
   under "rate schedule effective date" instead.""",
}
HELPER_RULES = list(RULES)


def rules_text(names):
    """Numbered rule block built from RULES, in the order given."""
    return "\n".join(f"{i}. {RULES[n]}" for i, n in enumerate(names, 1)) + "\n"


SHARED = """
Topics to look for:
{topics}

""" + FIELDS + """
Rules:
""" + rules_text(HELPER_RULES)

INSTRUCTIONS = FILE_HEADER + SHARED + """
DOCUMENTS:
{documents}
"""

MCP_INSTRUCTIONS = MCP_HEADER + SHARED + """
When you have read the documents, give your final answer in the required findings format.
"""

MCP_CONFIG = ROOT / "mcp_sources.json"
MCP_TOOLS = ["mcp__sources__list_documents", "mcp__sources__read_document", "mcp__sources__search_documents"]


def load_documents(carrier):
    files = sorted(p for p in LIBRARY.iterdir() if p.is_file() and p.name.startswith(carrier))
    if not files:
        sys.exit(f"No documents in library/ starting with '{carrier}'")
    return {p.name: p.read_text(encoding="utf-8") for p in files}


def build_prompt(docs):
    blocks = "\n\n".join(
        f'<document file="{name}">\n{text}\n</document>' for name, text in docs.items()
    )
    topics = topics_text()
    return INSTRUCTIONS.format(topics=topics, documents=blocks)


def call_claude(prompt):
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    cmd = [
        "claude", "-p",
        "--tools", "",
        "--output-format", "json",
        "--json-schema", json.dumps(SCHEMA),
    ]
    # Prompt goes via stdin; no shell is involved.
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, env=env, timeout=600)
    if proc.returncode != 0:
        sys.exit(f"claude failed ({proc.returncode}):\n{proc.stderr or proc.stdout}")
    result = json.loads(proc.stdout)
    structured = result.get("structured_output")
    if not structured:
        sys.exit(f"No structured_output in response:\n{proc.stdout[:2000]}")
    return structured["findings"], _meta(result)


def _meta(result):
    return {
        "turns": result.get("num_turns"),
        "cost_usd": result.get("total_cost_usd"),
        "seconds": round((result.get("duration_ms") or 0) / 1000, 1),
    }


def build_mcp_prompt(carrier):
    topics = topics_text()
    return MCP_INSTRUCTIONS.format(carrier=carrier, topics=topics)


def call_claude_mcp(prompt):
    """Model fetches documents itself through the sources MCP server. Returns findings, tool calls, meta."""
    env = {**os.environ, "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
    cmd = [
        "claude", "-p",
        "--mcp-config", str(MCP_CONFIG),
        "--strict-mcp-config",
        "--tools", "",
        "--allowedTools", *MCP_TOOLS,
        "--output-format", "stream-json", "--verbose",
        "--max-turns", "15",
        "--json-schema", json.dumps(SCHEMA),
    ]
    proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, env=env, timeout=900)
    tool_calls, result = [], None
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                # StructuredOutput is how the final answer is delivered, not a lookup: not recorded.
                if block.get("type") == "tool_use" and block.get("name") != "StructuredOutput":
                    tool_calls.append({"tool": block["name"].removeprefix("mcp__sources__"),
                                       "arguments": block.get("input", {})})
        elif event.get("type") == "result":
            result = event
    if result is None:
        sys.exit(f"claude failed ({proc.returncode}), no result event:\n{proc.stderr[-2000:]}")
    structured = result.get("structured_output")
    if result.get("is_error") or not structured:
        sys.exit(f"claude returned no findings (subtype={result.get('subtype')}, "
                 f"turns={result.get('num_turns')}):\n{json.dumps(result)[:2000]}")
    return structured["findings"], tool_calls, _meta(result)


def _squash(text):
    return " ".join(text.lower().split())


def period_in_source(period, source_text):
    """Period text appears in the source, ignoring case/whitespace, with or without its (...) part."""
    src = _squash(source_text)
    full = _squash(period)
    short = _squash(re.sub(r"\s*\([^)]*\)", "", period))
    return bool(full) and (full in src or (bool(short) and short in src))


def verify(findings, docs):
    warnings = []
    for f in findings:
        ev, src, period = f.get("evidence"), f.get("source_file"), f.get("period_covered")
        if ev is None:
            f["verified"] = None  # gap finding: nothing to verify
        else:
            f["verified"] = src in docs and ev in docs[src]
            if not f["verified"]:
                warnings.append(f"UNVERIFIED [{f['topic']}] in {src}: {ev!r}")
        if period is not None and not (src in docs and period_in_source(period, docs[src])):
            f["verified"] = False
            warnings.append(f"UNVERIFIED PERIOD [{f['topic']}] in {src}: period_covered {period!r} not in source")
    return warnings


def print_table(findings):
    rows = [(f["topic"], str(f["value"]), str(f["source_file"]), str(f.get("period_covered")))
            for f in findings]
    headers = ("topic", "value", "source_file", "period_covered")
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("-" * len(line))
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)))


def main():
    args = sys.argv[1:]
    mcp_mode = "--mcp" in args
    args = [a for a in args if a != "--mcp"]
    if len(args) != 1 or args[0] not in CARRIERS:
        sys.exit(f"Usage: python3 helper.py <{'|'.join(CARRIERS)}> [--mcp]")
    carrier = args[0]

    # The carrier's files are always loaded by code: in file mode they go in the prompt,
    # in --mcp mode they are used only for the word-for-word evidence check.
    docs = load_documents(carrier)
    tool_calls = None
    if mcp_mode:
        findings, tool_calls, meta = call_claude_mcp(build_mcp_prompt(carrier))
    else:
        findings, meta = call_claude(build_prompt(docs))
    warnings = verify(findings, docs)

    RUNS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = RUNS / f"{stamp}-{carrier}{'-mcp' if mcp_mode else ''}.json"
    record = {
        "carrier": carrier,
        "mode": "mcp" if mcp_mode else "file",
        "timestamp": stamp,
        "files_read": list(docs) if not mcp_mode else sorted(
            {c["arguments"].get("file_name") for c in tool_calls if c["tool"] == "read_document"} - {None}),
        "findings": findings,
        "warnings": warnings,
        **meta,
    }
    if mcp_mode:
        record["tool_calls"] = tool_calls
    out.write_text(json.dumps(record, indent=2))

    if mcp_mode:
        print(f"Carrier: {carrier}  mode: mcp  documents read via tools: {', '.join(record['files_read']) or 'none'}")
    else:
        print(f"Carrier: {carrier}  files: {', '.join(docs)}")
    print_table(findings)
    print()
    if mcp_mode:
        print("Tool calls (in order):")
        for i, c in enumerate(tool_calls, 1):
            print(f"  {i:>2}. {c['tool']}({json.dumps(c['arguments'])})")
        print(f"Turns: {meta['turns']}  Cost: ${meta['cost_usd']:.4f}  Seconds: {meta['seconds']}")
    if warnings:
        for w in warnings:
            print(f"WARNING: {w}")
    else:
        print("No warnings: every evidence quote found verbatim in its source file.")
    print(f"Saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
