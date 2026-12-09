"""Metrics of the API and its worker, for Prometheus (`GET /metrics`).

A trace shows one request in detail; the metrics count all of them: how many, how many
failed, how long they took, and how near the service is to its limits. Most come from
the events of the traces as they are added (`TraceMetrics`), the same in the API and
in the worker: model calls, tools, the model calls of stages 1 and 2, guardrails,
answers and money. The HTTP requests are counted by the middleware of trace ids
(`api/logs.py`), the refusals of the limits where they are made, and the queue and the
day's spending are read from Redis when the metrics are asked for.

The worker serves no HTTP: after every check, and every 30 seconds, it puts a
snapshot of its metrics in Redis (`push`), and `GET /metrics` adds every live
snapshot to the API's own, labelled `process="worker"` and `worker=<host-pid>`; a
snapshot not renewed in five minutes is gone. A worker that restarts counts from
zero, which Prometheus's `rate()` takes as a reset.

No metric has a user or a key as a label: `/metrics` asks for no key, and what it
shows is sums. The Anthropic SDK repeats a 429 or a 5xx itself before the loop sees
the call: `model_calls_total` counts how each call ended, not those repeats.
"""

import asyncio
import json
import os
import socket

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    disable_created_metrics,
    generate_latest,
)
from prometheus_client.core import Metric
from prometheus_client.parser import text_string_to_metric_families

disable_created_metrics()  # a `_created` series for every label set is only noise

REGISTRY = CollectorRegistry()
SNAPSHOT = "metrics:worker:{worker}"
SNAPSHOT_TTL_S = 300
PUSH_TIMEOUT_S = 5
WORKER = f"{socket.gethostname()}-{os.getpid()}"

# Seconds: from a cached answer to a full check, which may take the agent's 240 s.
SECONDS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160, 240)

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests by endpoint (its template) and status.",
    ["endpoint", "status"],
    registry=REGISTRY,
)
HTTP_SECONDS = Histogram(
    "http_request_seconds",
    "Seconds from a request to the end of its response (a stream too).",
    ["endpoint"],
    buckets=SECONDS,
    registry=REGISTRY,
)
IN_FLIGHT = Gauge(
    "requests_in_flight", "HTTP requests being answered.", registry=REGISTRY
)
MODEL_CALLS = Counter(
    "model_calls_total",
    "Calls of the agent's model by how they ended: ok, timeout, rate_limit (429), "
    "server (5xx), connection, other; skipped: a call Claude was not asked, its "
    "breaker open after failures (the local model answered).",
    ["provider", "model", "outcome"],
    registry=REGISTRY,
)
MODEL_SECONDS = Histogram(
    "model_call_seconds",
    "Seconds of a call of the agent's model that answered.",
    ["provider"],
    buckets=SECONDS,
    registry=REGISTRY,
)
TOOL_CALLS = Counter(
    "tool_calls_total",
    "Tool calls by how they ended (ok or the kind of failure).",
    ["tool", "outcome"],
    registry=REGISTRY,
)
TOOL_SECONDS = Histogram(
    "tool_seconds",
    "Seconds of a tool call.",
    ["tool"],
    buckets=SECONDS,
    registry=REGISTRY,
)
STAGE_SECONDS = Histogram(
    "stage_seconds",
    "Seconds of the parts of stages 1 and 2 inside the tools: extraction, "
    "redline_search (search and rerank), redline_model.",
    ["stage"],
    buckets=SECONDS,
    registry=REGISTRY,
)
GUARDRAIL_EVENTS = Counter(
    "guardrail_events_total",
    "Guardrails: where (question, tool, answer) and what was done (blocked, noted, "
    "warned, image_removed, lease_removed, unchecked).",
    ["where", "action"],
    registry=REGISTRY,
)
PII_MASKED = Counter(
    "pii_masked_total", "Personal data masked, by kind.", ["kind"], registry=REGISTRY
)
ANSWERS = Counter(
    "answers_total",
    "Answers by stop reason and whether they came from the cache; the share that is "
    "not final is the share of requests the agent could not answer in full.",
    ["stop_reason", "cached"],
    registry=REGISTRY,
)
NO_SOURCE_ANSWERS = Counter(
    "answers_without_source_total",
    "Final answers that searched (the corpus, the registry, the notes), found nothing "
    "and read no lease: what the agent says then has no source, the system's \"I "
    "don't know\". Answers that did not search are not counted, nor one that says it "
    "does not know after a search found fragments beside the point: a lower bound.",
    registry=REGISTRY,
)
REDLINES = Counter(
    "redlines_total",
    "Redlines by outcome: settled by the sources, referred (a point the sources do not "
    "settle, for the lawyer's decision) or not_covered (no answer in the sources).",
    ["outcome"],
    registry=REGISTRY,
)
COST = Counter(
    "cost_usd_total",
    "Dollars spent on models, by model (late: a tool's cost after it was given up).",
    ["model"],
    registry=REGISTRY,
)
REFUSED = Counter(
    "refused_total",
    "Requests refused by the limits: minute (requests a minute, 429), budget (the "
    "day's dollars of a key, 429), redis (the limits cannot be held, 503).",
    ["reason"],
    registry=REGISTRY,
)
INTERNAL_ERRORS = Counter(
    "internal_errors_total",
    "Requests that broke, by endpoint; a stream that broke after it began still has "
    "status 200 in http_requests_total, and counts here.",
    ["endpoint"],
    registry=REGISTRY,
)
FALLBACKS = Counter(
    "fallbacks_total",
    "Calls the local model answered because Claude could not, by why: rate_limit, "
    "server, timeout, connection, or breaker (Claude skipped after failures).",
    ["reason"],
    registry=REGISTRY,
)
DEGRADED_ANSWERS = Counter(
    "degraded_answers_total",
    "Answers the local model gave a step of, marked degraded.",
    registry=REGISTRY,
)
CHECK_JOBS = Counter(
    "check_jobs_total",
    "Tries of background checks by how they ended.",
    ["outcome"],
    registry=REGISTRY,
)
TRACES_DELETED = Counter(
    "traces_deleted_total",
    "Traces deleted for being older than TRACE_KEEP_DAYS (api/retention.py).",
    registry=REGISTRY,
)
TRACES_BYTES = Gauge(
    "traces_bytes",
    "Bytes of the traces on disk, read when the metrics are asked for: it grows if "
    "the cleaning stops or no worker runs.",
    registry=REGISTRY,
)
QUEUE_DEPTH = Gauge(
    "check_queue_depth",
    "Checks waiting in the queue for a worker.",
    registry=REGISTRY,
)
BUDGET_SPENT = Gauge(
    "budget_spent_usd_today",
    "Dollars counted today (UTC) on all keys, the reserves of running requests too.",
    registry=REGISTRY,
)

# The searches whose empty result is a request's "nothing found", by the field of
# their result that holds what they found; and the tools that, when they work, read a
# lease or the corpus, so that the answer has a source whatever the searches found.
SEARCHES = {
    "search_corpus": "fragments",
    "find_leases": "leases",
    "recall_notes": "notes",
}
READS = {"get_lease", "read_lease_section", "extract_red_flags", "draft_redline"}

# Measured by the API alone: a worker's own copies of them stay at zero, and are left
# out of its snapshot.
API_ONLY = {
    "http_requests",
    "http_request_seconds",
    "requests_in_flight",
    "refused",
    "internal_errors",
    "check_queue_depth",
    "budget_spent_usd_today",
    "traces_bytes",
}

# Measured by the workers alone: the API's own copies stay at zero, and are left out.
WORKER_ONLY = {"check_jobs", "traces_deleted"}


def error_outcome(event: dict) -> str:
    """How a model error ended, for `model_calls_total`: by its HTTP status when it
    has one, since the SDK raises some 5xx (529, overloaded) as its general
    `APIStatusError`; by the name of its error otherwise (a timeout, a connection)."""
    status = event.get("status")
    if status == 429:
        return "rate_limit"
    if status and status >= 500:
        return "server"
    if status:
        return "other"  # 400, 401, 403: the request itself
    return MODEL_ERRORS.get(event["error"].split(":", 1)[0], "other")


MODEL_ERRORS = {
    "RateLimitError": "rate_limit",
    "InternalServerError": "server",
    "OverloadedError": "server",
    "ServiceUnavailableError": "server",
    "APITimeoutError": "timeout",
    "APIConnectionError": "connection",
}


def provider(model: str) -> str:
    return "anthropic" if model.startswith("claude") else "local"


class TraceMetrics:
    """Counts the events of one trace as they are added: give `observe` to the
    trace as its listener (or call it from one)."""

    def __init__(self):
        self.model = "unknown"
        self.searches = 0  # of the corpus, the registry or the notes, in this trace
        self.found = 0  # sources: searches that found something, documents read

    def observe(self, event: dict) -> None:
        kind = event["kind"]
        for pii_kind, n in (event.get("pii") or {}).items():
            PII_MASKED.labels(pii_kind).inc(n)
        if kind == "request":
            self.model = event.get("model") or self.model
        elif kind == "model":
            model = event.get("model") or self.model  # the local one in a fallback
            self.model_call(event["latency_s"], "ok", model)
            COST.labels(model).inc(event["cost_usd"])
        elif kind == "model_timeout":
            self.model_call(None, "timeout")
            COST.labels(self.model).inc(event["cost_usd"])
        elif kind == "model_error":
            self.model_call(None, error_outcome(event))
        elif kind == "tool":
            TOOL_CALLS.labels(event["name"], event["error_kind"] or "ok").inc()
            TOOL_SECONDS.labels(event["name"]).observe(event["latency_s"])
            if not event["error_kind"]:
                self.result(event["name"], event.get("content", ""))
        elif kind == "tool_model":
            self.stage(event)
        elif kind == "tool_after_stop":
            COST.labels("late").inc(event["cost_usd"])
        elif kind == "guardrail":
            self.guardrail(event)
        elif kind == "guardrail_error":
            GUARDRAIL_EVENTS.labels("answer", "unchecked").inc()
        elif kind == "fallback":
            # The failed call of Claude, which the alert of its errors counts: the
            # fallback took it before the loop could see it as a model_error. One the
            # breaker skipped counts too (skipped): while it is open Claude is asked
            # once a minute, and the alert must not fall quiet for lack of calls.
            reason = event["reason"]
            self.model_call(None, "skipped" if reason == "breaker" else reason)
            FALLBACKS.labels(reason).inc()
            COST.labels(self.model).inc(event.get("cost_usd", 0.0))
        elif kind == "stop":
            ANSWERS.labels(event["reason"], "no").inc()
            if event.get("degraded"):
                DEGRADED_ANSWERS.inc()
            if event["reason"] == "final" and self.searches and not self.found:
                NO_SOURCE_ANSWERS.inc()
        elif kind == "cache_hit":
            ANSWERS.labels("final", "yes").inc()  # only final answers are cached

    def model_call(
        self, seconds: float | None, outcome: str, model: str | None = None
    ) -> None:
        model = model or self.model
        MODEL_CALLS.labels(provider(model), model, outcome).inc()
        if seconds is not None:
            MODEL_SECONDS.labels(provider(model)).observe(seconds)

    def result(self, tool: str, content: str) -> None:
        """What a tool that worked gave: what a search found, a document read, the
        outcome of a redline. A search result that is not the tool's JSON (a warning
        put before an injected document) counts as found: it holds text."""
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            data = None
        if tool in SEARCHES:
            self.searches += 1
            if not isinstance(data, dict) or data.get(SEARCHES[tool]):
                self.found += 1
        if tool in READS:
            self.found += 1
        if tool == "draft_redline" and isinstance(data, dict):
            if data.get("verdict") == "not_covered":
                REDLINES.labels("not_covered").inc()
            elif data.get("needs_decision"):
                REDLINES.labels("referred").inc()
            else:
                REDLINES.labels("settled").inc()

    @staticmethod
    def stage(event: dict) -> None:
        COST.labels(event["model"]).inc(event["cost_usd"])
        if event["stage"] == "extraction":
            STAGE_SECONDS.labels("extraction").observe(event["latency_s"])
        elif event["stage"] == "redline":
            STAGE_SECONDS.labels("redline_search").observe(event["search_s"])
            STAGE_SECONDS.labels("redline_model").observe(event["generation_s"])

    @staticmethod
    def guardrail(event: dict) -> None:
        where = event["where"]
        if where == "question":
            action = "blocked" if event.get("blocked") else "noted"
            GUARDRAIL_EVENTS.labels(where, action).inc()
        elif where == "tool":
            GUARDRAIL_EVENTS.labels(where, "warned").inc()
        elif where == "answer":
            if event.get("removed"):
                GUARDRAIL_EVENTS.labels(where, "image_removed").inc()
            if event.get("unknown_leases"):
                GUARDRAIL_EVENTS.labels(where, "lease_removed").inc()


async def push(redis) -> None:
    """The worker's snapshot, for the API to add to its own; a Redis that does not
    answer gets `PUSH_TIMEOUT_S`, so that a check never waits on its metrics."""
    await asyncio.wait_for(
        redis.set(
            SNAPSHOT.format(worker=WORKER), generate_latest(REGISTRY), ex=SNAPSHOT_TTL_S
        ),
        PUSH_TIMEOUT_S,
    )


async def snapshots(redis) -> dict[str, str]:
    """The live snapshots of the workers, by worker."""
    found = {}
    async for key in redis.scan_iter(match=SNAPSHOT.format(worker="*")):
        key = key.decode() if isinstance(key, bytes) else key
        if (text := await redis.get(key)) is not None:
            found[key.rsplit(":", 1)[1]] = (
                text.decode() if isinstance(text, bytes) else text
            )
    return found


def exposition(workers: dict[str, str]) -> bytes:
    """The API's metrics and the workers' snapshots in one text, each sample labelled
    with its process; a family that both have is one family."""
    families: dict[str, Metric] = {}

    def add(family, labels: dict) -> None:
        merged = families.get(family.name)
        if merged is None:
            merged = families[family.name] = Metric(
                family.name, family.documentation, family.type, family.unit
            )
        for s in family.samples:
            merged.add_sample(s.name, {**s.labels, **labels}, s.value, s.timestamp)

    for family in REGISTRY.collect():
        if family.name not in WORKER_ONLY:
            add(family, {"process": "api"})
    for worker, text in sorted(workers.items()):
        for family in text_string_to_metric_families(text):
            if family.name not in API_ONLY:
                add(family, {"process": "worker", "worker": worker})

    class Merged:
        def collect(self):
            yield from families.values()

    out = CollectorRegistry()
    out.register(Merged())
    return generate_latest(out)


def stats(text: str) -> dict:
    """A few sums of the metrics (`exposition`), for the demo page (`GET /stats`):
    counted since each process started, the API's and its workers' together. The
    questions are the answers of the API, the checks the jobs of the workers."""
    samples = [
        s for family in text_string_to_metric_families(text) for s in family.samples
    ]

    def total(name: str, **labels) -> float:
        return sum(
            s.value
            for s in samples
            if s.name == name and all(s.labels.get(k) == v for k, v in labels.items())
        )

    def by(name: str, label: str, **labels) -> dict[str, int]:
        out: dict[str, int] = {}
        for s in samples:
            if s.name == name and all(s.labels.get(k) == v for k, v in labels.items()):
                out[s.labels[label]] = out.get(s.labels[label], 0) + int(s.value)
        return out

    answered = total("answers_total", process="api")
    final = total("answers_total", process="api", stop_reason="final")
    model_calls = by("model_calls_total", "outcome")
    return {
        "counted_since": "the start of each process",
        "questions": {
            "answered": int(answered),
            "from_cache": int(total("answers_total", process="api", cached="yes")),
            "not_answered_in_full": int(answered - final),
            "without_source": int(total("answers_without_source_total", process="api")),
            "degraded": int(total("degraded_answers_total", process="api")),
            "blocked": int(
                total("guardrail_events_total", where="question", action="blocked")
            ),
        },
        "checks": {
            "waiting": int(total("check_queue_depth")),
            "by_outcome": by("check_jobs_total", "outcome"),
        },
        "model_calls": {
            "ok": model_calls.get("ok", 0),
            "failed": sum(
                n for k, n in model_calls.items() if k not in ("ok", "skipped")
            ),
        },
        # by every process: a question may ask for a check too
        "redlines": by("redlines_total", "outcome"),
        "refused": by("refused_total", "reason"),
        "cost_usd": round(total("cost_usd_total"), 4),
        "spent_today_usd": round(total("budget_spent_usd_today"), 4),
    }
