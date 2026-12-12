# Multi-agent research briefing

**The problem.** Comparing suppliers means reading many documents, some out of date, some unreadable, some
contradicting each other. A model asked to summarise them in one go will quietly fill the gaps, and the reader
cannot tell a checked fact from a guess.

**The approach.** One helper agent per carrier reads that carrier's documents through a read-only source
server. Merging, freshness checks and period checks happen in code, not in the prompt. Only the merged
findings reach the model that writes the briefing. When a document cannot be read, the run records why, and
the briefing says "could not be checked" rather than "not found".

**One result.** When some source documents failed, the briefing still came out, with the affected figures
labelled as unconfirmed instead of stated as facts. A 16-point automatic check of that briefing passed 16 of
16, after a first version scored 13 of 16 and the writer's rule and one of the checks were fixed. The
no-failure briefing passes 10 of 10. All carriers, prices and documents are invented.

## Where this applies

Any comparison built from many documents of uneven quality:

- **Procurement and vendor selection:** rates, contracts and performance reports from several suppliers, side by side.
- **Market and competitor research:** pulling findings from reports of different ages.
- **Due diligence:** a briefing that clearly separates confirmed facts from figures that could not be checked.

The same structure carries over: one agent per source, merging and freshness checks in code, failures recorded, and unconfirmed figures labelled instead of guessed.

## What production would add

- Real sources: live databases, web pages and PDFs, not a fixed fictional library.
- Access control, so each user only sees the sources they are allowed to see.
- Many more runs on varied document sets, and tests written by someone other than the builder.
- Source citations in the briefing, so each figure links to where it came from.
- Handling for conflicting figures that goes further than flagging them.
- Cost and time limits per run, and alerts when a source starts failing.

## How it works

```mermaid
flowchart LR
    S["Source server<br/>read-only"] --> H["Helpers<br/>one per carrier"]
    H --> M["Merge<br/>freshness, periods"]
    M --> W["Writer<br/>sees merged facts"]
    W --> B["Briefing<br/>unconfirmed labelled"]
    H -.-> F["Failure noted<br/>could not be checked"]
```

- **Hub and spoke:** `coordinator.py` runs one helper per carrier in parallel; helpers never talk to each other.
- **Read-only MCP source server** (`sources_server.py`) that serves only the files in `library/`.
- **Merging, freshness and comparability in code.** A document is fresh up to 90 days old, ageing from 91 to
  180 days and stale after that. The period a document covers is kept apart from its date.
- **Failure handling:** failures are classified, runs can resume from where they stopped, and "not found" is
  kept apart from "could not be checked".
- **Unconfirmed figures** are labelled in the briefing instead of being presented as facts.

## Sample: part of a briefing when a source failed

A test run deliberately made `redcliff_contract.txt` fail with a permission error. The briefing (all data
invented) opens with what could not be checked, then marks the figure that depended on it:

```
## Coverage and limits

Failed documents
- redcliff_contract.txt. Category: permission. Attempts: 1.

Incomplete comparisons
- conflict check for redcliff fuel surcharge is incomplete: redcliff_contract.txt failed

Unconfirmed figures
- Redcliff, fuel surcharge: 12% applied to the linehaul charge [redcliff_rates.txt]
  (unconfirmed: redcliff_contract.txt failed, so it could not be cross-checked).
```

And in the comparison table:

| Topic | Carrier | Value [source file] | Freshness |
|---|---|---|---|
| Termination notice | Redcliff | could not be checked: redcliff_contract.txt failed | n/a (no finding) |
| Liability limit per shipment | Seaway | not found in the documents | n/a (no finding) |
| On-time performance | Redcliff | 91.0%, Q3 2025 [redcliff_performance.txt] | stale (2025-10-12) |
| On-time performance | Seaway | Over 99% on-time delivery (marketing claim) [seaway_brochure.txt] | age unknown (undated) |

"Could not be checked" (the source failed) and "not found" (the source was read and says nothing) are kept
apart, and a stale or undated figure is labelled instead of being mixed in with current ones.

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
2. Copy `mcp_sources.example.json` to `mcp_sources.json` and replace `/path/to/project-4-research` with the full
   path to this folder. That file is ignored by git because the paths are machine-specific.
3. Install and log in to Claude Code, then run `python3 coordinator.py --passes` from this folder. Output goes to `runs/`.

Model runs call `claude -p`, so they use your Claude login or plan.

## Limits

- Fictional data, a small library of documents and single runs. The checks were written by the same author as
  the pipeline, and one check was changed after seeing a failure.
