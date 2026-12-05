# Benchmark: 2026-12-05_baseline

Before prompt caching and parallel tools: the API (make api) and the worker on an Apple Silicon Mac, Redis db 15, Claude Haiku 5.5, no fallback.

Commit 59cb82e, 2026-12-05T18:57:53; 3 runs of each request; the answer cache emptied before each question; prompt caching: off.

| | questions | checks |
|---|---|---|
| requests counted (failed, degraded, no trace, cached) | 58 (1, 0, 0, 0) | 9 (0, 0, 0, 0) |
| e2e p50, s | 7.538 | 73.079 |
| e2e p95, s | 19.511 | – |
| e2e p99, s | 36.162 | – |
| e2e slowest, s | 36.162 | 84.556 |
| to the first text shown p50, s | 4.925 | – |
| to the first text shown p95, s | 15.899 | – |
| $ per 1000 | 2.0752 | 12.3809 |
| tokens uncached in / out | 15487 / 1053 | 62848 / 12192 |
| tokens cache write / read | 0 / 0 | 0 / 0 |

Median seconds by stage:

| stage | questions | checks |
|---|---|---|
| agent_model | 6.05 | 10.861 |
| tools | 0.34 | 61.291 |
| extraction | 0.0 | 12.383 |
| redline_search | 0.0 | 7.21 |
| redline_model | 0.0 | 34.599 |

The first text shown is the first line the stream sends: often a short remark of the agent before its tools, not yet the answer. `tools` holds the time of every tool, the extraction and the redlines below it too: the rows do not add up. A stage's seconds are summed over its calls, which may run at once (parallel tools): then e2e, not the stages, shows the time saved. p95 and p99 need 20 requests at least; below, they would be the slowest one, shown apart. With the prompt cache the API counts the input in three parts: uncached (after the last mark of the cache), written to the cache, and read from it; the whole input is their sum.

Cold, the first request after the API started: {'kind': 'question', 'e2e_s': 5.482, 'ttft_s': 3.718, 'cost_usd': 0.000926}.
