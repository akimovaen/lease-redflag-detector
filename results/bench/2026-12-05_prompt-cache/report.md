# Benchmark: 2026-12-05_prompt-cache

Prompt caching (agent-haiku-v5, rag-haiku-v6): the code of step 3 on top of abc9206, committed after this run. Otherwise as the baseline: the API and the worker on an Apple Silicon Mac, Redis db 15, Claude Haiku 5.5, no fallback.

Commit abc9206, 2026-12-05T20:41:41; 3 runs of each request; the answer cache emptied before each question; prompt caching: on.

| | questions | checks |
|---|---|---|
| requests counted (failed, degraded, no trace, cached) | 59 (0, 0, 0, 0) | 9 (0, 0, 0, 0) |
| e2e p50, s | 7.771 | 70.466 |
| e2e p95, s | 17.984 | – |
| e2e p99, s | 23.457 | – |
| e2e slowest, s | 23.457 | 79.521 |
| to the first text shown p50, s | 4.704 | – |
| to the first text shown p95, s | 14.012 | – |
| $ per 1000 | 0.98 | 10.8917 |
| tokens uncached in / out | 6 / 1034 | 33835 / 12590 |
| tokens cache write / read | 2746 / 11927 | 7488 / 27746 |

Median seconds by stage:

| stage | questions | checks |
|---|---|---|
| agent_model | 5.709 | 13.029 |
| tools | 0.1 | 56.326 |
| extraction | 0.0 | 11.957 |
| redline_search | 0.0 | 1.27 |
| redline_model | 0.0 | 37.061 |

The first text shown is the first line the stream sends: often a short remark of the agent before its tools, not yet the answer. `tools` holds the time of every tool, the extraction and the redlines below it too: the rows do not add up. A stage's seconds are summed over its calls, which may run at once (parallel tools): then e2e, not the stages, shows the time saved. p95 and p99 need 20 requests at least; below, they would be the slowest one, shown apart. With the prompt cache the API counts the input in three parts: uncached (after the last mark of the cache), written to the cache, and read from it; the whole input is their sum.

Cold, the first request after the API started: {'kind': 'question', 'e2e_s': 5.249, 'ttft_s': 3.204, 'cost_usd': 0.001027}.
