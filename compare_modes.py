#!/usr/bin/env python3
"""Compare the latest --mcp helper run with the latest file-mode run for each carrier.

Usage: python3 compare_modes.py [carrier ...]   (default: every carrier with both kinds of run)

Per topic it compares source files and value text, and checks for findings present in only
one mode. Findings are matched by evidence quote: same source file, and one quote (bullets and
whitespace normalised) equal to or contained in the other.
Value text is compared as plain strings, so wording differences are reported too.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNS = ROOT / "runs"
CARRIERS = ("northline", "redcliff", "seaway")


def latest(carrier, mcp):
    pattern = f"*-{carrier}-mcp.json" if mcp else f"*-{carrier}.json"
    files = sorted(RUNS.glob(pattern))
    return files[-1] if files else None


def norm(ev):
    """Quote without list bullets and extra whitespace, for matching only."""
    if ev is None:
        return None
    return " ".join(ev.replace("\n- ", " ").lstrip("- ").split())


def same_evidence(a, b):
    """Same finding if the quotes are equal or one quote contains the other (same source file)."""
    ea, eb = norm(a["evidence"]), norm(b["evidence"])
    if ea is None or eb is None:
        return ea is None and eb is None
    return a["source_file"] == b["source_file"] and (ea in eb or eb in ea)


def by_topic(findings):
    out = {}
    for f in findings:
        out.setdefault(f["topic"], []).append(f)
    return out


def compare(carrier):
    fpath, mpath = latest(carrier, False), latest(carrier, True)
    if not fpath or not mpath:
        print(f"== {carrier}: need both a file-mode and an mcp run (file={fpath}, mcp={mpath})\n")
        return
    frun, mrun = json.loads(fpath.read_text()), json.loads(mpath.read_text())
    ft, mt = by_topic(frun["findings"]), by_topic(mrun["findings"])
    print(f"== {carrier}: file {fpath.name}  vs  mcp {mpath.name}")

    differences, missing = [], []
    for topic in sorted(set(ft) | set(mt)):
        fl, ml = ft.get(topic, []), mt.get(topic, [])
        if not fl or not ml:
            missing.append(f"topic '{topic}' only in {'file' if fl else 'mcp'} mode")
            continue
        fsrc = sorted({str(x["source_file"]) for x in fl})
        msrc = sorted({str(x["source_file"]) for x in ml})
        only_f = [x for x in fl if not any(same_evidence(x, y) for y in ml)]
        only_m = [y for y in ml if not any(same_evidence(x, y) for x in fl)]
        fval = sorted(str(x["value"]) for x in fl)
        mval = sorted(str(x["value"]) for x in ml)
        if fsrc != msrc or fval != mval:
            differences.append((topic, fval, mval, fsrc, msrc))
        if len(fl) != len(ml) or only_f or only_m:
            for x in only_f:
                missing.append(f"[{topic}] only in file mode: {x['value']!r}  evidence={x['evidence']!r}")
            for y in only_m:
                missing.append(f"[{topic}] only in mcp mode: {y['value']!r}  evidence={y['evidence']!r}")

    if differences:
        print("Topics where value or source differs:")
        for topic, fval, mval, fsrc, msrc in differences:
            src = "same source" if fsrc == msrc else f"SOURCE DIFFERS file={fsrc} mcp={msrc}"
            print(f"  - {topic} ({src})")
            if topic == "marketing claims":
                print(f"      file: {len(fval)} claims   mcp: {len(mval)} claims (wording compared below by evidence)")
            else:
                print(f"      file: {' | '.join(fval)}")
                print(f"      mcp : {' | '.join(mval)}")
    else:
        print("Topics where value or source differs: none")
    print("Findings present in only one mode:" if missing else "Findings present in only one mode: none")
    for m in missing:
        print(f"  - {m}")

    def cost(r):
        c = r.get("cost_usd")
        return f"${c:.4f}" if c is not None else "n/a"
    print(f"Cost/time  file: {cost(frun)}, {frun.get('seconds', 'n/a')}s, {frun.get('turns', 'n/a')} turns"
          f"   |   mcp: {cost(mrun)}, {mrun.get('seconds', 'n/a')}s, {mrun.get('turns', 'n/a')} turns, "
          f"{len(mrun.get('tool_calls', []))} tool calls")
    print(f"Warnings   file: {len(frun.get('warnings', []))}   mcp: {len(mrun.get('warnings', []))}\n")


if __name__ == "__main__":
    for c in (sys.argv[1:] or CARRIERS):
        if latest(c, False) or latest(c, True):
            compare(c)
