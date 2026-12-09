# ClaudeErrorsHigh fired on a real server

On 2026-12-09 the alert of `monitoring/alerts.yml` was fired end to end, not on made-up
histories: `docker compose --profile monitoring up --build` on an Apple Silicon Mac
started the API, its worker and Redis with a Prometheus, an Alertmanager and the
receiver of `monitoring/receiver.py`, which stands for the person on duty. Claude was
made to fail by an invalid `ANTHROPIC_API_KEY`, given in the environment of that run
only (`.env` untouched), so every call was refused with 401 and cost nothing; the
local model was off (`FALLBACK_MODEL=`), and a 401 does not fall back anyway. $0.

A question was sent every 20 s for 10 minutes: 30 questions, each answered 503, as a
question is when Claude refuses the request itself.

| seconds from the first question | what happened |
|---|---|
| 0 | the first question, 503 |
| 126 | Prometheus: `ClaudeErrorsHigh` pending (more than a fifth of the calls failed, out of five at least) |
| 434 | firing, after the five minutes the rule holds it (`for: 5m`) |
| about 455 | the receiver logged it, firing, with its summary, description and runbook |
| 600 | the questions stopped |
| 739 | resolved in Prometheus, and the receiver logged the resolution |

Files: `timeline.jsonl` (the questions and every change of state, sampled each 20 s,
so a time is known to 20 s), `receiver.jsonl` (the two lines the receiver wrote).

What it does not show: an outage of Claude itself (5xx, time-outs) rather than a
refused key, which the alert counts the same way; and a receiver that pages a person:
a deployment would put e-mail or Slack in the webhook's place. The summary of the alert
says questions go to the local model; with a 401, as here, they do not (the runbook
says so).
