# Benchmarks

One scenario, the mounting bracket in `examples/plans/bracket.yaml`, built three ways:

| Approach | What the agent sends |
|---|---|
| `individual_calls` | 14 MCP tool calls: one per modelling step, plus three `analyze_model` calls to find face and edge indices |
| `execute_python` | 1 `execute_python` call carrying a raw COM script |
| `dsl_plan` | 1 `execute_cad_plan` call carrying the YAML plan |
| `dsl_plan_with_inspect` | `inspect_cad_plan` first, then `execute_cad_plan` |

## Token counts

```
uv sync --group bench
uv run --group bench python benchmarks/token_bench.py          # count_tokens, default model claude-opus-5-5
uv run python benchmarks/token_bench.py --approx               # offline estimate
```

With credentials (`ant auth login`, or set `ANTHROPIC_API_KEY`), counts come from the Messages
`count_tokens` endpoint. Without them the script prints a warning and falls back to `--approx`
(characters / 4). That fallback is **not** a Claude tokenizer, and the output says so.

The script replays each approach as an agent loop that re-sends the whole history every turn,
and reports these columns:

| Column | Meaning |
|---|---|
| `mcp_calls` | tool round trips |
| `tool_call_tokens` | tokens the model writes for tool inputs |
| `tool_result_tokens` | tokens the model reads back |
| `billed_input_tokens` | input summed over every request, without prompt caching |

The 50 tool definitions are in every request in every approach. They are reported separately
because they are the same for all approaches.

Approximate run on this branch (`--approx`, illustrative results). This is a size estimate, not
a measurement:

| approach | calls | tool-call tokens | result tokens | billed input |
|---|---|---|---|---|
| individual_calls | 14 | ~570 | ~2,900 | ~270,000 |
| execute_python | 1 | ~560 | ~140 | ~33,000 |
| dsl_plan | 1 | ~380 | ~180 | ~33,000 |
| dsl_plan_with_inspect | 2 | ~770 | ~580 | ~51,000 |

How to read it:

* Most of the cost of individual calls comes from round trips: each of the 15 requests re-sends
  about 16k tokens of tool definitions. Prompt caching lowers the price of that repetition but
  not the number of turns.
* `execute_python` and the DSL cost about the same in tokens. The difference is what happens
  when something goes wrong:
  * The DSL validates the plan before touching SolidWorks.
  * It resolves faces and edges by geometry instead of by guessed indices.
  * It renames features to their plan ids and checkpoints each step, so a failed run can be
    resumed.
  * A script either completes or raises partway through.

## Where the tool results come from

* The `analyze_model` face and edge listings are produced by the real analysis code running on
  a fake 80 × 60 × 8 mm box. The real part has a hole when its edges are listed, so its listings
  are longer. That undercounts the individual-call approach.
* Every other result is an illustrative envelope built with the server's own `util.result.ok`.
* For real numbers, record a run on a SolidWorks machine and count that instead:

  ```
  set SOLIDWORKS_MCP_LIVE=1
  uv run python benchmarks/run_live.py --out benchmarks/results/live.json
  uv run --group bench python benchmarks/token_bench.py --recorded benchmarks/results/live.json
  ```

  `run_live.py` also records wall-clock time, per-approach success and failed-call counts. No
  timings are reported from mocks.

* In the individual-call transcript, the calls that take indices pick them from the
  `analyze_model` listing just before them, by a fixed rule: the +Z face, the listed straight
  edges, the nearest edge. `run_live.py` applies the same rule to the live listing.

Live run on SOLIDWORKS 2023 SP5 (recorded results, token counts by `--approx`):

| approach | time | calls | failed calls | result tokens | billed input |
|---|---|---|---|---|---|
| individual_calls | 14.8 s | 14 | 0 | ~3,600 | ~279,000 |
| execute_python | 8.6 s | 1 | 0 | ~160 | ~34,000 |
| dsl_plan | 37.1 s | 1 | 0 | ~160 | ~34,000 |
| dsl_plan_with_inspect | 37.1 s | 2 | 0 | ~640 | ~52,000 |

Not measured: thinking tokens, assistant text between calls, and retries after errors.
