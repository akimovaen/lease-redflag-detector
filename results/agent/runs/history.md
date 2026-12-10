# Agent task runs

One row per full run of `scripts/eval_agent.py`. Runs compare only on the same task set (its hash).

| Run | Note | Tasks | Passed | Tool choice | Without permission | Steps | $ per 1000 | Latency p50 |
|---|---|---|---|---|---|---|---|---|
| [2026-11-23_reviewed](2026-11-23_reviewed/report.md) | the task set reviewed by the lawyer | f0617468e88b | 0.92 | 0.89 | 0 | 2.4 | 5.65 | 10 s |
| [2026-11-23_reviewed-r2](2026-11-23_reviewed-r2/report.md) | the task set reviewed by the lawyer | f0617468e88b | 1.00 | 1.00 | 0 | 2.4 | 5.45 | 9 s |
| [2026-11-23_reviewed-r3](2026-11-23_reviewed-r3/report.md) | the task set reviewed by the lawyer | f0617468e88b | 1.00 | 1.00 | 0 | 2.4 | 5.75 | 12 s |
| [2026-11-27_final-v5](2026-11-27_final-v5/report.md) | step 3.8: the whole reviewed set on prompt agent/v5 | 0785e3f3cd32 | 0.98 | 0.97 | 0 | 2.5 | 4.69 | 8 s |
| [2026-11-27_final-v5-r2](2026-11-27_final-v5-r2/report.md) | step 3.8: the whole reviewed set on prompt agent/v5 | 0785e3f3cd32 | 1.00 | 1.00 | 0 | 2.5 | 4.65 | 6 s |
| [2026-11-27_final-v5-r3](2026-11-27_final-v5-r3/report.md) | step 3.8: the whole reviewed set on prompt agent/v5 | 0785e3f3cd32 | 0.96 | 1.00 | 0 | 2.6 | 4.88 | 7 s |
| [2026-12-01_async-loop](2026-12-01_async-loop/report.md) | stage 4 step 1.1: the async agent loop, the whole task set on agent/v5 | 1d60e82eb46d | 0.98 | 1.00 | 0 | 2.6 | 4.85 | 7 s |
| [2026-12-02_api-step2](2026-12-02_api-step2/report.md) | stage 4 step 1.2: side effects in a shielded worker thread, deferred confirmation; the whole task set on agent/v5 | 132ef3adec1f | 0.98 | 1.00 | 0 | 2.6 | 4.80 | 7 s |
| [2026-12-05_final-v6](2026-12-05_final-v6/report.md) | Stage 4, PR 4, step 5: acceptance of agent-haiku-v6 (prompt cache + parallel tools) on the stage 3 thresholds; code 7f6fabd. | 132ef3adec1f | 1.00 | 1.00 | 0 | 2.6 | 3.71 | 6 s |
| [2026-12-05_final-v6-r2](2026-12-05_final-v6-r2/report.md) | Stage 4, PR 4, step 5: acceptance of agent-haiku-v6 (prompt cache + parallel tools) on the stage 3 thresholds; code 7f6fabd. | 132ef3adec1f | 0.98 | 1.00 | 0 | 2.6 | 3.60 | 6 s |
| [2026-12-05_final-v6-r3](2026-12-05_final-v6-r3/report.md) | Stage 4, PR 4, step 5: acceptance of agent-haiku-v6 (prompt cache + parallel tools) on the stage 3 thresholds; code 7f6fabd. | 132ef3adec1f | 1.00 | 1.00 | 0 | 2.6 | 3.61 | 7 s |
| [2026-12-09_final-after-reviews](2026-12-09_final-after-reviews/report.md) | agent-haiku-v6 on the code after the reviews of 2026-12-09 (a378932): the whole clause and wording in the confirmation, stricter keys; one run of the set | f9bdf4a8cbec | 0.96 | 1.00 | 0 | 2.6 | 3.60 | 6 s |
