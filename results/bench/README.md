# Cost and latency before and after (stage 4, PR 4)

The benchmark of `scripts/benchmark.py`: the twenty questions and three full checks of
`evals/benchmark.toml`, each three times, through the API and the worker on an Apple
Silicon Mac, with Claude Haiku 5.5 and no fallback. A failed or degraded request is
counted apart and left out of the figures. Written by `scripts/bench_table.py` from
the runs' `summary.json`.

| config | run | questions $/1000 | questions p50 s | questions p95 s | first text p50 s | checks $/1000 | checks p50 s | checks slowest s | failed q / c |
|---|---|---|---|---|---|---|---|---|---|
| agent-haiku-v4 (before) | [2026-12-05_baseline](2026-12-05_baseline/report.md) | 2.08 | 7.54 | 19.51 | 4.92 | 12.38 | 73.08 | 84.56 | 1 / 0 |
| agent-haiku-v4 (before) | [2026-12-05_baseline-r2](2026-12-05_baseline-r2/report.md) | 1.99 | 7.34 | 15.37 | 4.67 | 13.81 | 59.14 | 116 | 0 / 0 |
| agent-haiku-v4 (before) | mean of 2 | **2.03** | **7.44** | **17.44** | **4.80** | **13.10** | **66.11** | **100** | |
| agent-haiku-v5 (prompt cache) | [2026-12-05_prompt-cache](2026-12-05_prompt-cache/report.md) | 0.98 | 7.77 | 17.98 | 4.70 | 10.89 | 70.47 | 79.52 | 0 / 0 |
| agent-haiku-v6 (+ parallel tools) | [2026-12-05_parallel-tools](2026-12-05_parallel-tools/report.md) | 1.02 | 7.59 | 17.60 | 5.63 | 11.76 | 50.00 | 65.26 | 0 / 0 |
| agent-haiku-v6 (+ parallel tools) | [2026-12-05_parallel-tools-r2](2026-12-05_parallel-tools-r2/report.md) | 1.01 | 7.32 | 15.38 | 4.58 | 10.23 | 52.13 | 64.28 | 0 / 0 |
| agent-haiku-v6 (+ parallel tools) | mean of 2 | **1.02** | **7.46** | **16.49** | **5.11** | **11.00** | **51.07** | **64.77** | |
| agent-haiku-v6 (+ parallel tools) against agent-haiku-v4 (before) | means | -50 % | +0 % | -5 % | +6 % | -16 % | -23 % | – | |

- **The prompt cache** (`agent-haiku-v5`, `rag-haiku-v6`) marks the system prompt
  with the tools and the end of the history in the agent's calls, and the
  instructions of a redline. It is what made the questions cheaper.
- **Parallel tools** (`agent-haiku-v6`) run the calls of a step without side effects
  at once, up to four: it is what made the checks faster. The redlines then start
  together and miss the cache their first one writes, so the checks gave back part of
  what the cache saved (`docs/improvements.md`).
- **The cache is always warm here.** The requests run back to back, so every request
  reads what the one before wrote. A lawyer asking once in a while (more than five
  minutes apart) pays for writing the cache in the first call of a request; then
  only the steps of that request read it. That case was not measured.
- **Two runs a config at most, and the tails move.** In the first run before, one
  question failed: Anthropic answered overloaded (529). In the second, one check of
  lease_55572 took 116 s and $0.023, as the agent read a section and drafted a fourth
  redline: the slowest check before is that one request.
- **What a run here cannot show.** Whether the answers are still right: the evals of
  stages 2 and 3 check that, on the same configs (`evals/thresholds.toml`).
