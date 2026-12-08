#!/usr/bin/env python3
"""Read-only MCP server (stdio) over the carrier documents in library/.

Run with: .venv/bin/python sources_server.py

Rules:
  * Never writes anything.
  * Never reads outside library/. The set of readable files is fixed at startup by
    listing library/; tool and resource input is only ever used as a lookup key into
    that set, never to build a path.
  * Never reads expected_facts.json or expected_findings.md (they live outside library/,
    and are also explicitly denied by name).
"""
import json
import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.resources.types import FunctionResource
from mcp.types import CallToolResult, TextContent, ToolAnnotations

ROOT = Path(__file__).resolve().parent
LIBRARY = ROOT / "library"
CARRIERS = ("northline", "redcliff", "seaway")
DOC_TYPES = ("rates", "contract", "performance", "brochure")
DENIED = {"expected_facts.json", "expected_findings.md"}
# Header lines such as "Agreement date: 2026-01-10", "Issued: 2025-10-12", "Dated: 2026-02-03".
DATE_LINE = re.compile(r"^[A-Za-z ]*\b(?:date|dated|issued)\b[A-Za-z ]*:\s*(\d{4}-\d{2}-\d{2})\s*$", re.I)


def _build_catalog():
    """Allowlist of documents: {file_name: metadata}. Built once from library/ only."""
    catalog = {}
    for p in sorted(LIBRARY.iterdir()):
        if not p.is_file() or p.is_symlink() or p.name in DENIED or p.suffix != ".txt":
            continue
        if p.resolve().parent != LIBRARY.resolve():
            continue
        stem = p.stem
        carrier, _, doc_type = stem.partition("_")
        if carrier not in CARRIERS or doc_type not in DOC_TYPES:
            continue
        catalog[p.name] = {"path": p, "carrier": carrier, "document_type": doc_type}
    return catalog


CATALOG = _build_catalog()


def _text(name):
    return CATALOG[name]["path"].read_text(encoding="utf-8")


def _printed_date(text):
    # Only the header block (before the first blank line after the title) carries the document date.
    for line in text.splitlines()[:8]:
        m = DATE_LINE.match(line.strip())
        if m:
            return m.group(1)
    return None


# ---------- structured results ----------

def _ok(payload):
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, indent=2))],
        structured_content=payload,
    )


def _error(category, message, retryable=False, **extra):
    payload = {"isError": True, "errorCategory": category, "isRetryable": retryable, "message": message, **extra}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, indent=2))],
        structured_content=payload,
        is_error=True,
    )


def _check_carrier(carrier):
    if carrier is None or carrier == "":
        return None, None
    c = carrier.strip().lower()
    if c not in CARRIERS:
        return None, _error(
            "validation",
            f"Unknown carrier {carrier!r}. Use one of {list(CARRIERS)}, or omit carrier to cover all.",
            valid_carriers=list(CARRIERS),
        )
    return c, None


# ---------- server ----------

mcp = MCPServer(
    name="carrier-sources",
    instructions=(
        "Read-only access to the freight carrier documents in library/ "
        "(northline, redcliff, seaway: rates, contract, performance, brochure). "
        "Use list_documents to see what exists, search_documents to find where a term appears, "
        "and read_document to get one document's full text."
    ),
)
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


@mcp.tool(
    name="list_documents",
    annotations=READ_ONLY,
    description=(
        "List the carrier documents available in the library, with metadata only (no document text).\n\n"
        "Use it for: finding out which documents exist before reading or searching, e.g. to see whether a "
        "carrier has a brochure, or which document is newest.\n"
        'Example input: {"carrier": "seaway"}  or  {} for every carrier.\n'
        "Arguments: carrier (optional) - one of northline, redcliff, seaway. Omit it to list all documents.\n"
        "Returns: {\"count\": N, \"documents\": [{\"file_name\", \"carrier\", \"document_type\" "
        "(rates | contract | performance | brochure), \"document_date\" (the date printed in the document's "
        "header as YYYY-MM-DD, or null if the document is undated)}]}.\n"
        "Does NOT: return document text, search inside documents, or interpret any figures.\n"
        "Use instead: read_document to get the full text of one file; search_documents to find which "
        "documents mention a word or figure.\n"
        "Errors: an unknown carrier returns errorCategory \"validation\" listing the valid carriers."
    ),
)
def list_documents(carrier: str | None = None) -> CallToolResult:
    c, err = _check_carrier(carrier)
    if err:
        return err
    docs = [
        {
            "file_name": name,
            "carrier": meta["carrier"],
            "document_type": meta["document_type"],
            "document_date": _printed_date(_text(name)),
        }
        for name, meta in CATALOG.items()
        if c is None or meta["carrier"] == c
    ]
    return _ok({"count": len(docs), "documents": docs})


@mcp.tool(
    name="read_document",
    annotations=READ_ONLY,
    description=(
        "Return the full text of ONE carrier document from the library, exactly as stored.\n\n"
        "Use it for: reading a document in full once you know its file name, e.g. to quote a clause "
        "or check the context around a figure.\n"
        'Example input: {"file_name": "redcliff_contract.txt"}\n'
        "Arguments: file_name (required) - an exact file name as returned by list_documents. "
        "Plain names only: paths, directories and files outside the library are refused.\n"
        "Returns: {\"file_name\", \"carrier\", \"document_type\", \"document_date\" (or null), "
        "\"line_count\", \"text\"}.\n"
        "Does NOT: accept paths or patterns, read several documents at once, search, or summarise.\n"
        "Use instead: list_documents if you do not know the exact file name; search_documents to find "
        "which document mentions a term without reading them all.\n"
        "Errors: a name containing a path separator or '..' returns errorCategory \"validation\"; a name "
        "that is not in the library returns errorCategory \"not_found\" with the list of valid file names."
    ),
)
def read_document(file_name: str) -> CallToolResult:
    valid = list(CATALOG)
    if not isinstance(file_name, str) or not file_name.strip():
        return _error("validation", "file_name is required. Call list_documents to see valid names.",
                      valid_file_names=valid)
    if "/" in file_name or "\\" in file_name or ".." in file_name or "\x00" in file_name:
        return _error(
            "validation",
            "file_name must be a plain file name from list_documents, not a path. "
            "Retry with one of valid_file_names.",
            valid_file_names=valid,
        )
    if file_name not in CATALOG:  # lookup only: the input never becomes a path
        return _error(
            "not_found",
            f"No document named {file_name!r} in the library. Retry with one of valid_file_names "
            "(exact, case-sensitive), or call search_documents to find the right one.",
            valid_file_names=valid,
        )
    meta = CATALOG[file_name]
    text = _text(file_name)
    return _ok({
        "file_name": file_name,
        "carrier": meta["carrier"],
        "document_type": meta["document_type"],
        "document_date": _printed_date(text),
        "line_count": len(text.splitlines()),
        "text": text,
    })


@mcp.tool(
    name="search_documents",
    annotations=READ_ONLY,
    description=(
        "Case-insensitive plain-text search across the carrier documents; returns every matching line.\n\n"
        "Use it for: finding where a term or figure appears, e.g. which documents mention \"liability\" "
        "or \"fuel surcharge\", before reading a document in full.\n"
        'Example input: {"query": "fuel surcharge", "carrier": "redcliff"}\n'
        "Arguments: query (required) - literal text, matched case-insensitively as a substring (no regex, "
        "no wildcards); carrier (optional) - northline, redcliff or seaway to limit the search.\n"
        "Returns: {\"query\", \"carrier\", \"count\", \"matches\": [{\"file_name\", \"line_number\" "
        "(1-based), \"line\"}]}. No match is a valid result: count 0 and an empty matches list, not an error. "
        "An absent term means the documents do not state it; it is not evidence of anything else.\n"
        "Does NOT: interpret meaning, find synonyms, rank results, or return whole documents.\n"
        "Use instead: read_document for the full text around a match; list_documents to see which "
        "documents exist.\n"
        "Errors: an empty query or unknown carrier returns errorCategory \"validation\"."
    ),
)
def search_documents(query: str, carrier: str | None = None) -> CallToolResult:
    if not isinstance(query, str) or not query.strip():
        return _error("validation", "query must be non-empty text. Retry with a word or phrase to find.")
    c, err = _check_carrier(carrier)
    if err:
        return err
    q = query.lower()
    matches = []
    for name, meta in CATALOG.items():
        if c is not None and meta["carrier"] != c:
            continue
        for i, line in enumerate(_text(name).splitlines(), start=1):
            if q in line.lower():
                matches.append({"file_name": name, "line_number": i, "line": line})
    return _ok({"query": query, "carrier": c, "count": len(matches), "matches": matches})


# ---------- resources: library://<file_name> ----------

def _register_resources():
    for name, meta in CATALOG.items():
        mcp.add_resource(FunctionResource(
            uri=f"library://{name}",
            name=name,
            description=f"{meta['carrier']} {meta['document_type']} document (read-only).",
            mime_type="text/plain",
            fn=(lambda n=name: _text(n)),
        ))


_register_resources()

if __name__ == "__main__":
    mcp.run("stdio")
