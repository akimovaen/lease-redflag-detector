# Benchmark: 2026-12-05_baseline-r2

The second run of the baseline (agent-haiku-v4, rag-haiku-v3: no prompt cache, tools in turn) through AGENT_CONFIG, on the code of step 5 on top of 7f6fabd; as the first otherwise. The reranker's score cache was warm here, unlike the first run.

Commit 7f6fabd, 2026-12-05T22:05:33; 3 runs of each request; the answer cache emptied before each question; prompt caching: off.

| | questions | checks |
|---|---|---|
| requests counted (failed, degraded, no trace, cached) | 59 (0, 0, 0, 0) | 9 (0, 0, 0, 0) |
| e2e p50, s | 7.336 | 59.136 |
| e2e p95, s | 15.374 | – |
| e2e p99, s | 18.199 | – |
| e2e slowest, s | 18.199 | 116.315 |
| to the first text shown p50, s | 4.669 | – |
| to the first text shown p95, s | 11.593 | – |
| $ per 1000 | 1.985 | 13.8123 |
| tokens uncached in / out | 14790 / 1012 | 75035 / 12617 |
| tokens cache write / read | 0 / 0 | 0 / 0 |

Median seconds by stage:

| stage | questions | checks |
|---|---|---|
| agent_model | 5.606 | 11.562 |
| tools | 0.114 | 45.338 |
| extraction | 0.0 | 11.832 |
| redline_search | 0.0 | 0.99 |
| redline_model | 0.0 | 33.496 |

The first text shown is the first line the stream sends: often a short remark of the agent before its tools, not yet the answer. `tools` holds the time of every tool, the extraction and the redlines below it too: the rows do not add up. A stage's seconds are summed over its calls, which may run at once (parallel tools): then e2e, not the stages, shows the time saved. p95 and p99 need 20 requests at least; below, they would be the slowest one, shown apart. With the prompt cache the API counts the input in three parts: uncached (after the last mark of the cache), written to the cache, and read from it; the whole input is their sum.

Cold, the first request after the API started: {'kind': 'question', 'e2e_s': 6.226, 'ttft_s': 3.36, 'cost_usd': 0.000969}.
