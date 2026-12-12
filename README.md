# Research coordinator (practice project)

A small multi-agent research pipeline. It reads fictional shipping-carrier documents (rate cards,
contracts, performance reports), extracts findings with one helper per carrier, merges them in code,
and asks Claude to write one comparison briefing. All carriers, prices and documents in `library/`
are invented.

## Ideas it demonstrates

- **Hub and spoke:** `coordinator.py` runs one helper per carrier in parallel; helpers never talk to each other.
- **Read-only MCP source server** (`sources_server.py`) that serves only the files in `library/`.
- **Merging, freshness and comparability in code**, not in the prompt (fresh 0-90 days, ageing 91-180, stale over 180).
- **Failure handling:** failures are classified, runs can resume, and "not found" is kept apart from "could not be checked".
- **Unconfirmed figures** are labelled in the briefing instead of being presented as facts.

## Run the checks (no model calls, no cost)

```
python3 check_merge.py
python3 check_periods.py
python3 check_failures.py
python3 check_resume.py
python3 check_unconfirmed.py
```

Each prints its passed/total count.

## Run the coordinator (uses Claude)

1. Create a virtual environment and install the `mcp` Python package: `python3 -m venv .venv && .venv/bin/pip install mcp`.
2. Copy `mcp_sources.example.json` to `mcp_sources.json` and replace `/path/to/project-4-research` with the full path to this folder. That file is ignored by git because the paths are machine-specific.
3. Install and log in to Claude Code, then run `python3 coordinator.py --passes` from this folder. Output goes to `runs/`.

Model runs call `claude -p`, so they use your Claude login or plan.
