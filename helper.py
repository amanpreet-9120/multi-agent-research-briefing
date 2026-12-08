#!/usr/bin/env python3
"""Research helper: reads ONE carrier's documents from library/ and returns findings.

Usage: python3 helper.py <carrier>   (carrier: northline, redcliff, seaway)

The model (`claude -p`) sees only the carrier's documents, passed in the prompt.
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "library"
RUNS = ROOT / "runs"
CARRIERS = ("northline", "redcliff", "seaway")

TOPICS = [
    "base rate per mile",
    "fuel surcharge",
    "liftgate fee",
    "contract term",
    "contract effective date",
    "termination notice",
    "liability limit per shipment",
    "on-time guarantee",
    "on-time performance",
    "damage rate",
    "performance period",
    "marketing claims",
]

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
                },
                "required": ["topic", "value", "evidence", "source_file", "document_date"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["findings"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You are a research assistant extracting facts about one freight carrier.
You know NOTHING except the documents below. Each document is marked with its file name.

Topics to look for:
{topics}

For each finding return: topic, value, evidence, source_file, document_date.
- evidence: an EXACT quote copied character-for-character from the document (no paraphrase, no ellipsis).
- source_file: the file name the quote comes from.
- document_date: the date printed in that document, exactly as written, or null if the document is undated.

Rules:
1. Use only what the documents state. Never fill a gap from general knowledge or assumptions.
2. If the same topic appears in two documents with different values, return BOTH as separate
   findings. Do not choose between them or reconcile them.
3. If a topic is not stated in any document, return one finding for it with value null,
   evidence null, source_file null and document_date null.
4. For "marketing claims", return one finding per distinct promotional claim you find.
5. A term and its remedy in the same clause (for example an on-time guarantee and the credit paid
   if it is missed) go in ONE finding, not two: put both in the value, and quote the clause as evidence.
6. If a marketing claim states a figure for one of the topics above (for example an on-time
   percentage), return it under "marketing claims" AND as a separate finding under that topic.

DOCUMENTS:
{documents}
"""


def load_documents(carrier):
    files = sorted(p for p in LIBRARY.iterdir() if p.is_file() and p.name.startswith(carrier))
    if not files:
        sys.exit(f"No documents in library/ starting with '{carrier}'")
    return {p.name: p.read_text(encoding="utf-8") for p in files}


def build_prompt(docs):
    blocks = "\n\n".join(
        f'<document file="{name}">\n{text}\n</document>' for name, text in docs.items()
    )
    topics = "\n".join(f"- {t}" for t in TOPICS)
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
    return structured["findings"]


def verify(findings, docs):
    warnings = []
    for f in findings:
        ev, src = f.get("evidence"), f.get("source_file")
        if ev is None:
            f["verified"] = None  # gap finding: nothing to verify
            continue
        ok = src in docs and ev in docs[src]
        f["verified"] = ok
        if not ok:
            warnings.append(f"UNVERIFIED [{f['topic']}] in {src}: {ev!r}")
    return warnings


def print_table(findings):
    rows = [(f["topic"], str(f["value"]), str(f["source_file"])) for f in findings]
    headers = ("topic", "value", "source_file")
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(headers)]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(line)
    print("-" * len(line))
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)))


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in CARRIERS:
        sys.exit(f"Usage: python3 helper.py <{'|'.join(CARRIERS)}>")
    carrier = sys.argv[1]

    docs = load_documents(carrier)
    findings = call_claude(build_prompt(docs))
    warnings = verify(findings, docs)

    RUNS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = RUNS / f"{stamp}-{carrier}.json"
    out.write_text(json.dumps({
        "carrier": carrier,
        "timestamp": stamp,
        "files_read": list(docs),
        "findings": findings,
        "warnings": warnings,
    }, indent=2))

    print(f"Carrier: {carrier}  files: {', '.join(docs)}")
    print_table(findings)
    print()
    if warnings:
        for w in warnings:
            print(f"WARNING: {w}")
    else:
        print("No warnings: every evidence quote found verbatim in its source file.")
    print(f"Saved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
