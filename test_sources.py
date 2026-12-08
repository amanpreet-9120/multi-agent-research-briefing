#!/usr/bin/env python3
"""Test sources_server.py over stdio with the MCP SDK client. No model involved.

Run with: .venv/bin/python test_sources.py   (add --show-descriptions to print tool descriptions)
"""
import sys
from pathlib import Path

import anyio
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parent
SERVER = ROOT / "sources_server.py"

results = []


def check(label, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {label}{('  [' + detail + ']') if detail else ''}")


def sc(result):
    return result.structured_content or {}


async def main(show_descriptions):
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # 1. tools and resources
            tools = (await session.list_tools()).tools
            resources = (await session.list_resources()).resources
            names = sorted(t.name for t in tools)
            check("1. three tools and 10 resources",
                  names == ["list_documents", "read_document", "search_documents"] and len(resources) == 10,
                  f"tools={names}, resources={len(resources)}")

            # 2. list_documents seaway
            r = await session.call_tool("list_documents", {"carrier": "seaway"})
            docs = sc(r).get("documents", [])
            brochure = [d for d in docs if d["file_name"] == "seaway_brochure.txt"]
            check("2. list_documents(seaway) -> 4 docs, brochure date null",
                  not r.is_error and len(docs) == 4 and len(brochure) == 1 and brochure[0]["document_date"] is None,
                  f"count={len(docs)}, brochure_date={brochure[0]['document_date'] if brochure else 'missing'}")

            # 3. read_document redcliff_contract.txt
            r = await session.call_tool("read_document", {"file_name": "redcliff_contract.txt"})
            check("3. read_document(redcliff_contract.txt) contains '15%'",
                  not r.is_error and "15%" in sc(r).get("text", ""))

            # 4. refusals
            r1 = await session.call_tool("read_document", {"file_name": "../expected_findings.md"})
            r2 = await session.call_tool("read_document", {"file_name": "expected_facts.json"})
            c1, c2 = sc(r1).get("errorCategory"), sc(r2).get("errorCategory")
            leaked = any("expected" in (sc(x).get("text") or "") for x in (r1, r2))
            check("4. ../expected_findings.md and expected_facts.json refused",
                  r1.is_error and r2.is_error and c1 in ("validation", "not_found")
                  and c2 in ("validation", "not_found") and not leaked
                  and sc(r1).get("isError") is True and "isRetryable" in sc(r1),
                  f"{c1}, {c2}")

            # 5. search liability in seaway
            r = await session.call_tool("search_documents", {"query": "liability", "carrier": "seaway"})
            files = sorted({m["file_name"] for m in sc(r).get("matches", [])})
            check("5. search(liability, seaway): no seaway_contract.txt matches",
                  not r.is_error and "seaway_contract.txt" not in files,
                  f"matched files={files}; seaway_performance.txt "
                  f"{'matched' if 'seaway_performance.txt' in files else 'has no match'}")

            # 6. empty search is not an error
            r = await session.call_tool("search_documents", {"query": "zzzz"})
            check("6. search(zzzz) -> empty result, not an error",
                  not r.is_error and sc(r).get("count") == 0 and sc(r).get("matches") == [])

            # 7. resource read
            rr = await session.read_resource("library://northline_rates.txt")
            text = rr.contents[0].text if rr.contents else ""
            check("7. resource library://northline_rates.txt readable",
                  "NORTHLINE" in text, f"{len(text)} chars")

            if show_descriptions:
                for t in tools:
                    print(f"\n===== {t.name} =====\n{t.description}")

    print(f"\n{sum(results)}/{len(results)} passed")
    return all(results)


if __name__ == "__main__":
    sys.exit(0 if anyio.run(main, "--show-descriptions" in sys.argv) else 1)
