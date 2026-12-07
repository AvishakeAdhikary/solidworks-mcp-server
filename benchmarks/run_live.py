"""Run the bracket scenario against a real SolidWorks and record what happened.

Usage (Windows, SolidWorks installed and licensed)::

    set SOLIDWORKS_MCP_LIVE=1
    uv run python benchmarks/run_live.py --out benchmarks/results/live.json
    uv run --group bench python benchmarks/token_bench.py --recorded benchmarks/results/live.json

Each approach builds the part in a new document by calling the server's tool
functions in-process (the same code an MCP client reaches, minus the stdio
transport). For each approach it records wall-clock time, whether every call
returned ``ok``, the number of failed calls, and the real tool results, which
``token_bench.py --recorded`` then counts instead of the illustrative ones.

In the individual-call transcript each index-taking call chooses its indices
from the ``analyze_model`` listing just before it, by a fixed rule (the +Z face,
the listed straight edges, the nearest edge), as an agent reading that listing
would. Here the rule is applied to the live listing, so the live part's own
numbering is used; no call is added.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402


def run_approach(server, turns: list[scenarios.Turn]) -> dict:
    results, failures = [], 0
    started = time.perf_counter()
    listing = None
    for turn in turns:
        arguments = dict(turn.input)
        if turn.pick is not None:
            if listing is None:
                raise RuntimeError(f"{turn.tool} picks from a listing, but none was read before it")
            arguments.update(turn.pick(listing))
        raw = getattr(server, turn.tool)(**arguments)
        if turn.tool == "analyze_model":
            listing = json.loads(raw).get("data")
        results.append(raw)
        if not json.loads(raw).get("ok"):
            failures += 1
    return {
        "seconds": round(time.perf_counter() - started, 2),
        "calls": len(turns),
        "failed_calls": failures,
        "success": failures == 0,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=HERE / "results" / "live.json")
    args = parser.parse_args(argv)

    if os.environ.get("SOLIDWORKS_MCP_LIVE", "").strip().lower() not in {"1", "true", "yes"}:
        print("Refusing to drive SolidWorks: set SOLIDWORKS_MCP_LIVE=1 first.", file=sys.stderr)
        return 2

    from solidworks_mcp import server

    connected = json.loads(server.connect_solidworks(launch=True))
    if not connected.get("ok"):
        print(json.dumps(connected, indent=2), file=sys.stderr)
        return 1

    runs = {}
    # Every approach opens its own part: new_document, NewDocument in the script,
    # or the plan's ``document: {mode: new}``.
    for name, turns in scenarios.approaches().items():
        runs[name] = run_approach(server, turns)
        server.close_document(save=False)
        print(f"{name}: {runs[name]['seconds']} s, failed calls: {runs[name]['failed_calls']}")

    args.out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "scenario": "bracket",
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "solidworks": connected.get("data", {}),
        "summary": {name: {k: v for k, v in run.items() if k != "results"} for name, run in runs.items()},
        "results": {name: run["results"] for name, run in runs.items()},
    }
    args.out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
