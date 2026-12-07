"""Token cost of the bracket scenario: individual MCP calls vs execute_python vs the DSL.

Usage::

    uv run --group bench python benchmarks/token_bench.py            # counts with count_tokens
    uv run python benchmarks/token_bench.py --approx                 # no API: labelled estimate
    uv run --group bench python benchmarks/token_bench.py --json out.json
    uv run --group bench python benchmarks/token_bench.py --recorded benchmarks/results/live.json

What is measured
----------------
Each approach is a transcript of tool calls and tool results (``scenarios.py``).
The conversation is replayed turn by turn, the way an agent loop re-sends the
whole history each turn:

* ``context_tokens[k]``: input tokens of request k (tool definitions + the
  user prompt + every earlier tool call and result).
* ``billed_input``: the sum over requests. This is what an agent loop without
  prompt caching pays for input.
* ``tool_call_tokens``: tokens the model has to *write* for its tool inputs
  (output tokens), counted as the growth that each tool_use block adds.
* ``tool_result_tokens``: tokens of the results the model reads.
* ``mcp_calls``: number of tool round trips.

Not measured: thinking, assistant prose between calls, retries after errors,
and wall-clock time (``run_live.py`` covers time and success on a SolidWorks
machine). Mock timings are never reported.

Counting
--------
With credentials (``ant auth login`` or ``ANTHROPIC_API_KEY``) and the
``anthropic`` package (``--group bench``), counts come from the Messages
``count_tokens`` endpoint for ``--model``. Otherwise ``--approx`` uses
characters / 4, which is **not** a Claude tokenizer and is labelled as such in
the output.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402

DEFAULT_MODEL = "claude-opus-5-5"
PROMPT = (
    "Model an 80 x 60 x 8 mm steel mounting plate with a 10 mm through hole in the centre, "
    "6 mm fillets on the four vertical edges, a 1 mm chamfer on the back top edge, "
    "material AISI 1020 and colour #3a6ea5."
)


def tool_definitions() -> list[dict]:
    from solidworks_mcp.server import mcp

    tools = asyncio.run(mcp.list_tools())
    return [
        {"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in tools
    ]


def transcript(turns: list[scenarios.Turn]) -> list[list[dict]]:
    """Message lists for each request of the loop: request k sees k completed turns."""
    messages: list[dict] = [{"role": "user", "content": PROMPT}]
    requests = [list(messages)]
    for n, turn in enumerate(turns):
        use_id = f"toolu_{n:02d}"
        messages.append(
            {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": use_id, "name": turn.tool, "input": turn.input}],
            }
        )
        messages.append(
            {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": use_id, "content": turn.result}],
            }
        )
        requests.append(list(messages))
    return requests


class ApiCounter:
    label = "count_tokens"

    def __init__(self, model: str):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model

    def count(self, messages: list[dict], tools: list[dict] | None) -> int:
        kwargs = {"model": self.model, "messages": messages}
        if tools:
            kwargs["tools"] = tools
        return self.client.messages.count_tokens(**kwargs).input_tokens


class ApproxCounter:
    label = "approximation: characters / 4 (not a Claude tokenizer)"

    def count(self, messages: list[dict], tools: list[dict] | None) -> int:
        text = json.dumps(messages, ensure_ascii=False)
        if tools:
            text += json.dumps(tools, ensure_ascii=False)
        return round(len(text) / 4)


def measure(name: str, turns: list[scenarios.Turn], counter, tools: list[dict]) -> dict:
    requests = transcript(turns)
    context = [counter.count(messages, tools) for messages in requests]
    call_tokens = 0
    result_tokens = 0
    for k in range(1, len(requests)):
        with_call = counter.count(requests[k][:-1], tools)
        call_tokens += with_call - context[k - 1]
        result_tokens += context[k] - with_call
    return {
        "approach": name,
        "mcp_calls": len(turns),
        "model_requests": len(requests),
        "final_context_tokens": context[-1],
        "billed_input_tokens": sum(context),
        "tool_call_tokens": call_tokens,
        "tool_result_tokens": result_tokens,
        "context_tokens_per_request": context,
    }


def load_recorded(path: Path, approaches: dict[str, list[scenarios.Turn]]) -> None:
    """Replace illustrative results with ones recorded by run_live.py (same order)."""
    recorded = json.loads(path.read_text(encoding="utf-8"))["results"]
    for name, results in recorded.items():
        turns = approaches.get(name)
        if turns is None or len(results) != len(turns):
            raise SystemExit(
                f"{path}: recorded '{name}' does not match the scenario's {len(turns or [])} turns"
            )
        approaches[name] = [scenarios.Turn(t.tool, t.input, r) for t, r in zip(turns, results, strict=True)]


def render(rows: list[dict], label: str, tools_tokens: int, source: str) -> str:
    head = (
        f"Bracket scenario, token counting: {label}\n"
        f"Tool results: {source}\n"
        f"Tool definitions in every request: {tools_tokens} tokens (same for all approaches)\n\n"
    )
    cols = [
        ("approach", 22),
        ("mcp_calls", 9),
        ("model_requests", 14),
        ("tool_call_tokens", 16),
        ("tool_result_tokens", 18),
        ("final_context_tokens", 20),
        ("billed_input_tokens", 19),
    ]
    lines = ["  ".join(c.ljust(w) for c, w in cols)]
    for row in rows:
        lines.append("  ".join(str(row[c]).ljust(w) for c, w in cols))
    return head + "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default=DEFAULT_MODEL, help="model id passed to count_tokens")
    parser.add_argument("--approx", action="store_true", help="skip the API; use characters / 4")
    parser.add_argument("--json", type=Path, help="also write the full results here")
    parser.add_argument("--recorded", type=Path, help="tool results recorded by run_live.py")
    args = parser.parse_args(argv)

    if args.approx:
        counter = ApproxCounter()
    else:
        try:
            counter = ApiCounter(args.model)
            counter.count([{"role": "user", "content": "ping"}], None)
        except Exception as exc:  # noqa: BLE001 - any setup failure means "fall back, and say so"
            print(
                f"count_tokens unavailable ({type(exc).__name__}: {exc}); using --approx.\n", file=sys.stderr
            )
            counter = ApproxCounter()

    approaches = scenarios.approaches()
    source = "illustrative (see scenarios.py)"
    if args.recorded:
        load_recorded(args.recorded, approaches)
        source = f"recorded live: {args.recorded}"

    tools = tool_definitions()
    prompt_only = [{"role": "user", "content": PROMPT}]
    tools_tokens = counter.count(prompt_only, tools) - counter.count(prompt_only, None)
    rows = [measure(name, turns, counter, tools) for name, turns in approaches.items()]
    print(render(rows, counter.label, tools_tokens, source))
    if args.json:
        payload = {
            "scenario": "bracket",
            "counting": counter.label,
            "model": args.model if isinstance(counter, ApiCounter) else None,
            "tool_results": source,
            "tool_definition_tokens": tools_tokens,
            "approaches": rows,
        }
        args.json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
