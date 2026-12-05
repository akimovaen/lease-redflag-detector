# Benchmark: 2026-12-05_parallel-tools-r2

The second run of agent-haiku-v6 (prompt cache, parallel tools), on the code of step 5 on top of 7f6fabd, which traces a tool call when it ends; as the first otherwise.

Commit 7f6fabd, 2026-12-05T22:21:37; 3 runs of each request; the answer cache emptied before each question; prompt caching: on.

| | questions | checks |
|---|---|---|
| requests counted (failed, degraded, no trace, cached) | 59 (0, 0, 0, 0) | 9 (0, 0, 0, 0) |
| e2e p50, s | 7.32 | 52.134 |
| e2e p95, s | 15.377 | – |
| e2e p99, s | 23.865 | – |
| e2e slowest, s | 23.865 | 64.281 |
| to the first text shown p50, s | 4.577 | – |
| to the first text shown p95, s | 12.738 | – |
| $ per 1000 | 1.0059 | 10.23 |
| tokens uncached in / out | 6 / 1032 | 31041 / 12004 |
| tokens cache write / read | 2931 / 12276 | 7021 / 24584 |

Median seconds by stage:

| stage | questions | checks |
|---|---|---|
| agent_model | 6.091 | 12.665 |
| tools | 0.12 | 52.227 |
| extraction | 0.0 | 12.773 |
| redline_search | 0.0 | 1.47 |
| redline_model | 0.0 | 35.071 |

The first text shown is the first line the stream sends: often a short remark of the agent before its tools, not yet the answer. `tools` holds the time of every tool, the extraction and the redlines below it too: the rows do not add up. A stage's seconds are summed over its calls, which may run at once (parallel tools): then e2e, not the stages, shows the time saved. p95 and p99 need 20 requests at least; below, they would be the slowest one, shown apart. With the prompt cache the API counts the input in three parts: uncached (after the last mark of the cache), written to the cache, and read from it; the whole input is their sum.

Cold, the first request after the API started: {'kind': 'question', 'e2e_s': 5.618, 'ttft_s': 3.606, 'cost_usd': 0.001088}.
