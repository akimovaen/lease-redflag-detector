# Load: 2026-12-09_one-worker

One API process (uvicorn) and one arq worker (max_jobs 10) on a Mac, Redis db 15, RATE_LIMIT_PER_MIN=1000 DAILY_BUDGET_USD=5; agent-haiku-v6.

Commit 07da933, 2026-12-09T10:54:07; one API process and 1 worker(s) on one machine; the answer cache emptied before every question and before the parallel batch.

| | requests (ok) | batch, s | finished a minute | e2e p50, s | e2e slowest, s | first text p50, s | longest queue wait, s | $ |
|---|---|---|---|---|---|---|---|---|
| questions, serial | 8 (8) | 67.908 | 7.07 | 7.986 | 15.098 | 6.022 | – | 0.0086 |
| questions, parallel | 8 (8) | 10.918 | 43.96 | 6.986 | 10.912 | 4.518 | – | 0.0068 |
| checks, serial | 3 (3) | 149.022 | 1.21 | 47.992 | 58.124 | – | 1.226 | 0.0349 |
| checks, parallel | 3 (3) | 49.342 | 3.65 | 46.282 | 49.341 | – | 0.533 | 0.0353 |

What running together changed (parallel against serial):

- questions: 6.22× the requests finished a minute, 0.87× the seconds of a request (p50).
- checks: 3.02× the requests finished a minute, 0.96× the seconds of a request (p50).

Median seconds by stage, from the traces:

| stage | questions, serial | questions, parallel | checks, serial | checks, parallel |
|---|---|---|---|---|
| agent_model | 5.83 | 5.582 | 14.193 | 12.191 |
| tools | 2.244 | 0.134 | 66.648 | 55.414 |
| extraction | 0.0 | 0.0 | 11.82 | 12.125 |
| redline_search | 0.0 | 0.0 | 3.25 | 1.66 |
| redline_model | 0.0 | 0.0 | 43.108 | 42.135 |

A batch is the time from its first request sent to its last one done. A stage's seconds are summed over its calls, which may run at once. The parallel batch runs after the serial one, so the model's prompt cache is warm for it: its cost is not the cost of a cold start.
