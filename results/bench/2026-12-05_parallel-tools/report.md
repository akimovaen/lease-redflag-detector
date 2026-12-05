# Benchmark: 2026-12-05_parallel-tools

Parallel tool calls (agent-haiku-v6 = v5 + parallel_tools): the code of step 4 on top of deb1dc7, committed after this run. Otherwise as the prompt-cache run: the API and the worker on an Apple Silicon Mac, Redis db 15, Claude Haiku 5.5, no fallback; the reranker's score cache warm in both.

Commit deb1dc7, 2026-12-05T21:26:50; 3 runs of each request; the answer cache emptied before each question; prompt caching: on.

| | questions | checks |
|---|---|---|
| requests counted (failed, degraded, no trace, cached) | 59 (0, 0, 0, 0) | 9 (0, 0, 0, 0) |
| e2e p50, s | 7.592 | 50.001 |
| e2e p95, s | 17.596 | – |
| e2e p99, s | 20.478 | – |
| e2e slowest, s | 20.478 | 65.261 |
| to the first text shown p50, s | 5.633 | – |
| to the first text shown p95, s | 12.471 | – |
| $ per 1000 | 1.0247 | 11.7644 |
| tokens uncached in / out | 7 / 1054 | 34359 / 14245 |
| tokens cache write / read | 2955 / 12795 | 7786 / 23255 |

Median seconds by stage:

| stage | questions | checks |
|---|---|---|
| agent_model | 5.687 | 12.423 |
| tools | 0.436 | 61.517 |
| extraction | 0.0 | 13.016 |
| redline_search | 0.0 | 1.58 |
| redline_model | 0.0 | 41.761 |

The first text shown is the first line the stream sends: often a short remark of the agent before its tools, not yet the answer. `tools` holds the time of every tool, the extraction and the redlines below it too: the rows do not add up. A stage's seconds are summed over its calls, which may run at once (parallel tools): then e2e, not the stages, shows the time saved. p95 and p99 need 20 requests at least; below, they would be the slowest one, shown apart. With the prompt cache the API counts the input in three parts: uncached (after the last mark of the cache), written to the cache, and read from it; the whole input is their sum.

Cold, the first request after the API started: {'kind': 'question', 'e2e_s': 5.411, 'ttft_s': 2.788, 'cost_usd': 0.001065}.
