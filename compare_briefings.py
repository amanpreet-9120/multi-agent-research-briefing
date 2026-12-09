#!/usr/bin/env python3
"""Compare the newest default-mode briefing with the newest --passes briefing.

Usage: python3 compare_briefings.py

Prints: sections present in one and not the other; each check_briefing.py check for both
(the 8 key checks, then the later freshness checks); the number of source-file citations in each;
and cost and wall time of each pipeline (from the "pipeline" record in each merged JSON).
"""
import json
import re
from pathlib import Path

from check_briefing import KEY_CHECKS, run_checks, sections

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
CITATION = re.compile(r"\b(?:northline|redcliff|seaway)_(?:rates|contract|performance|brochure)\.txt\b")


def newest(paths):
    paths = sorted(paths)
    return paths[-1] if paths else None


def pipeline_stats(briefing_path):
    merged = briefing_path.with_name(briefing_path.name.replace("-briefing.md", "-merged.json"))
    if not merged.exists():
        return None
    return json.loads(merged.read_text()).get("pipeline")


def main():
    default = newest(p for p in RUNS.glob("*-briefing.md") if not p.name.endswith("-passes-briefing.md"))
    passes = newest(RUNS.glob("*-passes-briefing.md"))
    if not default or not passes:
        raise SystemExit(f"need both briefings (default={default}, passes={passes})")
    texts = {"default": default.read_text(), "passes": passes.read_text()}
    print(f"default: {default.name}\npasses:  {passes.name}\n")

    secs = {k: list(sections(t)) for k, t in texts.items()}
    print("== Sections")
    print(f"  only in default: {[s for s in secs['default'] if s not in secs['passes']] or 'none'}")
    print(f"  only in passes:  {[s for s in secs['passes'] if s not in secs['default']] or 'none'}")
    print(f"  in both:         {len([s for s in secs['default'] if s in secs['passes']])} sections")

    print("\n== check_briefing.py checks             default  passes")
    results = {k: run_checks(t) for k, t in texts.items()}
    for i, ((label, d_ok), (_, p_ok)) in enumerate(zip(results["default"], results["passes"]), 1):
        if i == KEY_CHECKS + 1:
            print("  -- later checks (freshness) --")
        short = re.sub(r" \(found .*", "", label)
        print(f"  {i:>2}. {short[:70]:<70} {'PASS' if d_ok else 'FAIL':<8} {'PASS' if p_ok else 'FAIL'}")
    for k in ("default", "passes"):
        key = sum(ok for _, ok in results[k][:KEY_CHECKS])
        print(f"  {k}: {key}/{KEY_CHECKS} key checks, {sum(ok for _, ok in results[k])}/{len(results[k])} all")

    print("\n== Source-file citations")
    for k, t in texts.items():
        cites = CITATION.findall(t)
        print(f"  {k:<8} {len(cites):>4} citations, {len(set(cites))} distinct files")

    print("\n== Cost and wall time")
    for k, path in (("default", default), ("passes", passes)):
        st = pipeline_stats(path)
        if not st:
            print(f"  {k:<8} not recorded (merged JSON has no pipeline stats)")
            continue
        if k == "default":
            parts = f"helpers ${st['helpers_cost_usd']:.4f} + writer ${st['writer'].get('cost_usd') or 0:.4f}"
        else:
            parts = (f"doc pass ${st['docpass_cost_usd']:.4f} + cross ${st['cross_cost_usd']:.4f} + "
                     f"writer ${st['writer'].get('cost_usd') or 0:.4f}")
        print(f"  {k:<8} ${st['total_cost_usd']:.4f}  ({parts})   wall {st['wall_seconds']}s")


if __name__ == "__main__":
    main()
