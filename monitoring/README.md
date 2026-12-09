# Monitoring

The API serves its metrics and its workers' at `GET /metrics`, in the format of
Prometheus (`src/lease_redflag_detector/api/metrics.py`); `alerts.yml` holds the one
alert, `alerts_test.yml` the test that fires it (`promtool test rules`, in CI:
`.github/workflows/monitoring.yml`). No Prometheus runs in this project; to watch the
service, point one at the API:

```yaml
# prometheus.yml
scrape_configs:
  - job_name: lease-redflag
    scrape_interval: 15s
    static_configs:
      - targets: ["localhost:8000"]   # make api, or the port compose opens
rule_files:
  - monitoring/alerts.yml   # relative to this prometheus.yml, not to the repository
```

## ClaudeErrorsHigh

**What it means.** More than a fifth of the calls of Claude failed, as measured over
the last two minutes and held for five minutes (an outage of about five minutes or
more; a three-minute one does not page), out of five calls in five minutes at least:
timeouts, 429, 5xx, broken connections, errors of the request (401, 403, 400), or
calls the breaker sent straight to the local model after three failures in a row
(`agent/fallback.py`). The calls of the API's questions and of the workers' checks
count together.

**Who receives it.** Whoever runs the service, not the lawyers: in a real deployment
Alertmanager sends it by e-mail or Slack to the person on duty for the service, with
this runbook linked. Here that is the author; no Alertmanager runs in this project,
so nobody is paged yet (the REPORT's next steps).

**What the lawyers see.** Questions (`/ask`, `/ask/stream`) are answered by the local
model: `degraded: true`, a first sentence that says so, weaker answers. A full check
(`/checks`) fails with "The model is unavailable; start the check again later." Nothing
is cached meanwhile.

**Find the cause.**

1. `sum by (reason) (rate(fallbacks_total[5m]))` and
   `sum by (outcome) (rate(model_calls_total{provider="anthropic"}[5m]))`: which kind
   of failure it is.
2. A `fallback` or `model_error` event in a trace (`data/agent/traces/<trace id>.jsonl`;
   the id is in `X-Trace-Id` and in the log line `request`) names the error.

**Act on it.**

| Outcome | Likely cause | What to do |
|---|---|---|
| `server`, `timeout` | Anthropic is degraded | check https://status.anthropic.com; tell the lawyers that answers are weaker and checks wait; nothing to fix here |
| `rate_limit` | the account's rate limit | look at the account's limits in the Anthropic console; raise them, or lower `RATE_LIMIT_PER_MIN` |
| `connection` | the server cannot reach the API: network, DNS, a proxy | from the host: `curl -sI https://api.anthropic.com`; fix the network |
| `skipped` alone | the breaker is open | it tries Claude once a minute; look at the outcome of those tries above |
| `other` | an error of the request itself: 401 or 403 (a revoked key, a key without the right), 400 (a bad request of ours) | the error is in the trace's `model_error` event and in the log; 401/403: replace `ANTHROPIC_API_KEY` in `.env` and restart; 400: a bug, find it by the trace id |

An error of the request itself does not fall back to the local model, since a weaker
answer would hide it: while it lasts, questions get 503 ("The model is unavailable")
and checks fail, as before stage 4.

**It is over when** the share of failures falls below a fifth (the alert resolves),
`fallbacks_total` stops growing and new answers have `degraded: false`. Checks that
failed meanwhile have to be started again.
