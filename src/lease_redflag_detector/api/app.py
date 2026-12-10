"""The lawyer's agent over HTTP (stage 4).

    make api                                 uvicorn on http://127.0.0.1:8000, /docs

- `POST /ask`: a question, the answer as JSON;
- `POST /ask/stream`: the same as server-sent events: `text` (the step and a line of
  text as the model writes it, checked as the answer is; a text before tool calls is
  not the answer), `tool`
  (a tool call ended, and whether it failed), `pending` (an action waits for the
  lawyer), then `done` (what `/ask` returns) or `error`;
- `POST /checks`: a full check of a lease as a background job (202 and its id), done
  by the worker (`api/worker.py`); `GET /jobs/{id}`: its status and, when done, what
  `/ask` returns;
- `GET /confirmations`, `POST /confirmations/{id}`: the actions that wait for the
  lawyer, and her answer;
- `GET /alerts`: the alerts of Prometheus (`api/alerts.py`), for the demo page;
- `GET /health`.

Who asks is the user of the API key (`X-API-Key`; `API_KEYS` in `.env`, as
`key:user,key:user` with the users of configs/users.toml), never a field of the
request: the agent, the lease registry and the notes work for that user, as
`AS_USER=` does in the terminal.

A tool with a side effect does not wait for the lawyer here: it keeps the action
(`agent/pending.py`) and does nothing, and the code does the action when she
confirms it with a request of her own. No text of the model or of a document can
stand in for that request.

The process makes the async Anthropic client and loads the search models once, at
start (`lifespan`); each request gets its own toolbox and agent over them, and one
registry client per user. Building a request's agent and the tools with a side
effect run in worker threads, so that nothing a request waits for holds the others.
Unavailable model: 503 with Retry-After. A request that breaks: 500 with its trace
id, no details (they go to the log). An action waits for the lawyer 48 hours, then
expires (409). Every response carries its request's trace id in `X-Trace-Id`, and the
logs are JSON lines with it (`api/logs.py`).

A question goes through `api/limits.py` first: the requests per minute and the daily
dollars of its key (429 with Retry-After over them, 503 without Redis), then the
check for an order to drop the model's instructions or show them
(`guardrails/injection.py`, `BLOCKING`: 400 with a trace id, before the cache and the
budget, nothing spent), then the cache of answers
(`cached: true`, nothing spent). Its cost is added to the key's day
after it, and the answer is cached if it can be given again as it is.

A check (`POST /checks`) is queued only for a lease the user may read: the registry
is asked first, with no model (404 otherwise). Its job waits in the queue up to
`JOB_EXPIRES_H` hours for a worker; its trace id is the job's id and its try. arq
keeps the jobs and their results pickled in Redis, and this process reads them too:
Redis must not be open to anyone but the API and the worker.
"""

import asyncio
import datetime
import hashlib
import json
import logging
import os
import threading
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

import anthropic
import httpx
from arq.connections import ArqRedis
from arq.constants import default_queue_name
from arq.jobs import Job, JobStatus
from arq.worker import JobExecutionFailed
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from prometheus_client import CONTENT_TYPE_LATEST
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from redis.exceptions import RedisError

from lease_redflag_detector.agent.confirm import Pending
from lease_redflag_detector.agent.fallback import Breaker, FallbackModel, OllamaModel
from lease_redflag_detector.agent.loop import Agent, AgentConfig, Answer, StopReason
from lease_redflag_detector.agent.memory import MANIFEST, NoteStore, policy_version
from lease_redflag_detector.agent.pending import (
    EXPIRED,
    Decided,
    NotFound,
    PendingActions,
)
from lease_redflag_detector.agent.queue import ApprovalQueue
from lease_redflag_detector.agent.registry import LEASE_ID
from lease_redflag_detector.agent.registry_client import RegistryClient
from lease_redflag_detector.agent.tools import ToolError, TransientError
from lease_redflag_detector.agent.toolset import build_toolbox, search_models
from lease_redflag_detector.agent.trace import Trace
from lease_redflag_detector.agent.users import UnknownUser, get_user
from lease_redflag_detector.api import alerts, logs, metrics, retention
from lease_redflag_detector.api.limits import (
    AnswerCache,
    Limits,
    Refused,
    cacheable,
    key_hash,
)
from lease_redflag_detector.api.limits import (
    unavailable as no_redis,
)
from lease_redflag_detector.api.logs import TRACE_ID, TraceIds, new_trace_id
from lease_redflag_detector.api.metrics import TraceMetrics
from lease_redflag_detector.api.retention import KEEP_DAYS, MIN_KEEP_DAYS
from lease_redflag_detector.guardrails.injection import BLOCKING, scan
from lease_redflag_detector.guardrails.pii import mask

ROOT = Path(__file__).resolve().parents[3]
log = logging.getLogger("lease_redflag_detector.api.app")  # not __main__ under -m
CONFIG = ROOT / "configs" / "agent-haiku-v6.toml"
DEMO = Path(__file__).with_name("demo.html")
# The demo page may run its own inline script and styles and talk to this server
# alone: a slip that ever showed the model's text as HTML could then neither load a
# script from elsewhere nor send the key out.
DEMO_POLICY = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
TRACES = ROOT / "data" / "agent" / "traces"
RETRY_AFTER_S = 30  # when the model is unavailable
CHECK = "check_lease"  # the job of the worker
JOB_EXPIRES_H = 48  # a job no worker has taken by then is dropped


# Settings

EXAMPLE_KEY = "change-me"  # the keys of .env.example, public in the repository
# An empty key would let in a request with no X-API-Key at all; a short one is guessed.
MIN_KEY_LEN = 16


class BadKey(ValueError):
    """A key of API_KEYS is one of the template's, empty or too short. The message
    never repeats the key: it would go to a terminal or a log."""


class Settings(BaseModel):
    api_keys: dict[str, str]  # key → user
    config: Path = CONFIG
    redis_url: str = "redis://localhost:6379/0"
    rate_limit_per_min: int = 4  # requests per key
    daily_budget_usd: float = 0.20  # per key, UTC day
    cache_ttl_s: int = 12 * 3600
    # The local model that answers questions when Claude cannot (`agent/fallback.py`);
    # empty: none, and a question then gets 503 as before.
    fallback_model: str = "qwen3:8b"
    ollama_host: str = "http://localhost:11434"
    # Days a trace is kept (`api/retention.py`); two at least, since an action waits
    # 48 hours for the lawyer and names its trace.
    trace_keep_days: float = Field(KEEP_DAYS, ge=MIN_KEEP_DAYS)
    # The Prometheus that scrapes /metrics, whose alerts `/alerts` shows; empty: none.
    prometheus_url: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        """`API_KEYS="key:user,key:user"`; every user must be in configs/users.toml,
        and every key must be the user's own, `MIN_KEY_LEN` characters at least
        (`BadKey`). The limits from
        `REDIS_URL`, `RATE_LIMIT_PER_MIN`, `DAILY_BUDGET_USD`, `CACHE_TTL_S`, the
        local model from `FALLBACK_MODEL` (empty: none) and `OLLAMA_HOST`,
        `TRACE_KEEP_DAYS`, `PROMETHEUS_URL`, and the agent's config from
        `AGENT_CONFIG` (relative to the project; an earlier one, to measure it
        again), when set."""
        load_dotenv(ROOT / ".env")
        keys = {}
        for pair in filter(None, os.environ.get("API_KEYS", "").split(",")):
            key, _, user = pair.strip().partition(":")
            if key.startswith(EXAMPLE_KEY):
                raise BadKey(
                    f"the key of {user} is the template's, which is public; make "
                    "your own"
                )
            if len(key) < MIN_KEY_LEN:
                raise BadKey(
                    f"the key of {user} has {len(key)} characters; make one of "
                    f"{MIN_KEY_LEN} or more (e.g. openssl rand -hex 16)"
                )
            if key in keys:  # the later user would take it over in silence
                raise BadKey(f"the key of {user} is also the key of {keys[key]}")
            get_user(user)  # UnknownUser for a user not in configs/users.toml
            keys[key] = user
        names = {
            "redis_url": "REDIS_URL",
            "rate_limit_per_min": "RATE_LIMIT_PER_MIN",
            "daily_budget_usd": "DAILY_BUDGET_USD",
            "cache_ttl_s": "CACHE_TTL_S",
            "ollama_host": "OLLAMA_HOST",
            "trace_keep_days": "TRACE_KEEP_DAYS",
            "prometheus_url": "PROMETHEUS_URL",
        }
        set_ = {f: os.environ[v] for f, v in names.items() if os.environ.get(v)}
        if "FALLBACK_MODEL" in os.environ:  # set and empty turns it off
            set_["fallback_model"] = os.environ["FALLBACK_MODEL"]
        if os.environ.get("AGENT_CONFIG"):
            set_["config"] = ROOT / os.environ["AGENT_CONFIG"]
        return cls(api_keys=keys, **set_)


@lru_cache
def get_settings() -> Settings:
    return Settings.from_env()


# Schemas

Question = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]


class AskRequest(BaseModel):
    question: Question


class PendingOut(BaseModel):
    id: str
    question: str  # what the lawyer is asked to confirm


class AskResponse(BaseModel):
    answer: str
    stop_reason: StopReason
    steps: int
    cost_usd: float
    latency_s: float
    trace_id: str
    pending: list[PendingOut] = Field(
        description="Actions that wait for the lawyer: POST /confirmations/{id}."
    )
    cached: bool = Field(False, description="Given from the cache: nothing spent.")
    degraded: bool = Field(
        False,
        description="Claude was down and the local model answered a step: weaker, "
        "and the answer says so.",
    )


class Decision(BaseModel):
    approve: bool


class ConfirmationOut(BaseModel):
    id: str
    tool: str
    question: str
    status: str  # waiting, applying, approved, declined, failed, expired
    result: dict | None
    created_at: str


LeaseId = Annotated[str, StringConstraints(pattern=LEASE_ID, max_length=40)]


class CheckRequest(BaseModel):
    lease_id: LeaseId
    submit: bool = Field(
        False,
        description="Also submit it for the committee's review: an action that "
        "waits for the lawyer, as in /ask.",
    )


class JobOut(BaseModel):
    id: str
    status: Literal["queued", "in_progress", "complete", "failed"]
    lease_id: str
    submit: bool
    result: AskResponse | None = None
    detail: str | None = None  # why it failed
    trace_id: str | None = None


class ErrorOut(BaseModel):
    detail: str
    trace_id: str | None = None


# The services of the process


class Services:
    """What the process makes once: the model client, the search, the stores, a
    registry client per user."""

    def __init__(
        self,
        config: AgentConfig,
        client: anthropic.AsyncAnthropic,
        retriever,
        queue: ApprovalQueue,
        notes: NoteStore,
        pending: PendingActions,
        limits: Limits,
        cache: AnswerCache,
        jobs: ArqRedis,
        traces: Path = TRACES,
        local: OllamaModel | None = None,
    ):
        self.config = config
        self.client = client
        self.retriever = retriever
        self.queue = queue
        self.notes = notes
        self.pending = pending
        self.limits = limits
        self.cache = cache
        self.jobs = jobs
        self.traces = traces
        self.local = local
        self.breaker = Breaker()  # one for the process: Claude is down for all
        # What an answer depends on besides the question, the user and the notes;
        # the corpus and the policy are read once, as the search is.
        self.versions = {
            "model": config.model,
            "config": config.name,
            "prompt": config.prompt,
            "stop_prompt": config.stop_prompt,
            "policy": policy_version(),
            "corpus": hashlib.sha256(MANIFEST.read_bytes()).hexdigest()[:16],
        }
        self.registries: dict[str, RegistryClient] = {}
        self.lock = threading.Lock()

    def registry(self, user: str) -> RegistryClient:
        with self.lock:
            if user not in self.registries:
                self.registries[user] = RegistryClient(user=user)
            return self.registries[user]

    def cache_versions(self) -> dict:
        return {**self.versions, "notes": self.notes.revision()}

    def agent(
        self, user: str, confirm: "DeferringConfirmer", fallback: bool = False
    ) -> Agent:
        """`fallback`: the local model answers when Claude cannot, if there is one
        (only the API's questions; a check in the worker fails instead)."""
        config = self.config.model_copy(deep=True)
        config.user = user
        tools = build_toolbox(
            config,
            registry=self.registry(user),
            retriever=self.retriever,
            warm=False,
            queue=self.queue,
            confirm=confirm,
            memory=self.notes,
        )
        agent = Agent.from_config(config, tools, client=self.client)
        if fallback and self.local:
            agent.model = FallbackModel(agent.model, self.local, self.breaker)
        return agent


def get_services(request: Request) -> Services:
    return request.app.state.services


class DeferringConfirmer:
    """Keeps an action for the lawyer to confirm later, and tells whoever listens."""

    def __init__(
        self,
        pending: PendingActions,
        user: str,
        on_pending: Callable[[PendingOut], None] | None = None,
    ):
        self.pending = pending
        self.user = user
        self.on_pending = on_pending
        self.kept: list[PendingOut] = []

    def __call__(self, question: str) -> bool:
        return False  # a tool that does not say what it would do is not done

    def defer(self, question: str, action: dict) -> Pending:
        action_id = self.pending.add(self.user, question, action)
        out = PendingOut(id=action_id, question=question)
        self.kept.append(out)
        if self.on_pending:
            self.on_pending(out)
        return Pending(action_id)


def current_user(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Header()] = None,
) -> str:
    # No header is refused before the table is read, whatever keys it holds.
    user = settings.api_keys.get(x_api_key) if x_api_key else None
    if user is None:
        raise HTTPException(401, "A valid X-API-Key header is needed.")
    request.state.user = user  # for the request's log line (`TraceIds`)
    return user


CurrentUser = Annotated[str, Depends(current_user)]
ServicesDep = Annotated[Services, Depends(get_services)]


class Caller(BaseModel):
    user: str
    api_key: str


async def admitted(
    user: CurrentUser,
    services: ServicesDep,
    x_api_key: Annotated[str | None, Header()] = None,
) -> Caller:
    """The caller of a question, within the requests per minute of the key (429, or
    503 without Redis)."""
    try:
        await services.limits.admit(x_api_key)
    except Refused as e:
        raise refused(e) from None
    return Caller(user=user, api_key=x_api_key)


def refused(e: Refused) -> HTTPException:
    metrics.REFUSED.labels(e.reason).inc()
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    return HTTPException(e.status, e.detail, headers=headers)


async def reserve(services: Services, caller: Caller) -> str:
    """Reserve the most a request may cost on the key's day (429 over the budget, or
    503 without Redis); `settle` replaces it by the real cost."""
    try:
        return await services.limits.reserve(caller.api_key)
    except Refused as e:
        raise refused(e) from None


async def settle(services: Services, spend: str, run: "Run | None") -> None:
    """However the request ended: shielded, so that a client that went away cannot
    stop it. What a tool still running spends later comes through `late_costs`."""
    cost = run.trace.cost_usd if run else 0.0
    if run:
        run.settled = True  # with the cost read above, before any other step runs
    await asyncio.shield(services.limits.settle(spend, cost))


LATE: set[asyncio.Task] = set()  # counting a late cost; kept until it ends


def late_costs(services: Services, spend: str) -> Callable[[float], None]:
    """Add to the key's day the cost of a tool that ended after its request."""
    loop = asyncio.get_running_loop()

    def add(cost: float) -> None:
        task = loop.create_task(services.limits.add(spend, cost))
        LATE.add(task)
        task.add_done_callback(LATE.discard)

    return lambda cost: loop.call_soon_threadsafe(add, cost)


Admitted = Annotated[Caller, Depends(admitted)]


async def instructions(
    services: Services, caller: Caller, question: str
) -> JSONResponse | None:
    """400 for a question of a kind in `BLOCKING`, with a trace of its own; None for
    any other, whose other kinds the agent notes. The agent refuses it too
    (`blocked`), but here it costs no reserve and reaches no cache."""
    question = mask(question)[0]
    findings = scan(question)
    kinds = sorted({f.kind for f in findings} & BLOCKING)
    if not kinds:
        return None
    trace_id = request_trace_id()
    trace = Trace(
        services.traces / f"{trace_id}.jsonl",
        listener=TraceMetrics().observe,
        trace_id=trace_id,
    )
    await asyncio.to_thread(
        trace.add,
        "guardrail",
        where="question",
        question=question,
        user=caller.user,
        kinds=sorted({f.kind for f in findings}),
        found=[f.text for f in findings],
        blocked=True,
    )
    return JSONResponse(
        ErrorOut(
            detail=(
                f"The question looks like an instruction to the model ({', '.join(kinds)})"
                "; ask about a lease, the policy or a document."
            ),
            trace_id=trace_id,
        ).model_dump(),
        status_code=400,
    )


async def from_cache(
    services: Services, caller: Caller, question: str
) -> tuple[str, AskResponse | None]:
    """The cache key of the question, and its answer if one is kept; a hit leaves a
    trace of its own. The key is of the masked question, which is what the model
    gets: questions that differ only in a phone or the like have one answer."""
    question, found = mask(question)
    versions = await asyncio.to_thread(services.cache_versions)
    key = services.cache.key(question, caller.user, versions)
    hit = await services.cache.get(key)
    if hit is None:
        return key, None
    trace_id = request_trace_id()
    trace = Trace(
        services.traces / f"{trace_id}.jsonl",
        listener=TraceMetrics().observe,
        trace_id=trace_id,
    )
    await asyncio.to_thread(
        trace.add,
        "cache_hit",
        question=question,
        pii=dict(found) or None,
        user=caller.user,
        cache_key=key,
    )
    return key, AskResponse(
        **hit, cost_usd=0.0, latency_s=0.0, trace_id=trace_id, pending=[], cached=True
    )


async def keep(services: Services, key: str, run: "Run", answer: Answer) -> AskResponse:
    """The response, cached if it can be given again as it is."""
    response = run.response(answer)
    if cacheable(answer.stop_reason, response.pending, run.trace.events):
        await services.cache.put(
            key,
            {
                "answer": response.answer,
                "stop_reason": response.stop_reason,
                "steps": response.steps,
            },
        )
    return response


class Run:
    """One request: its trace, its confirmer and its agent. `late` gets the cost of a
    tool that ended after the request was settled (`settle`), to count it too."""

    def __init__(
        self,
        services: Services,
        user: str,
        listener: Callable[[dict], None] | None = None,
        on_pending: Callable[[PendingOut], None] | None = None,
        late: Callable[[float], None] | None = None,
        trace_id: str | None = None,
        fallback: bool = False,
    ):
        self.trace_id = trace_id or request_trace_id()
        self.settled = False
        counted = TraceMetrics()

        def hear(event: dict) -> None:
            counted.observe(event)
            if listener:
                listener(event)
            if event["kind"] == "tool_after_stop" and self.settled and late:
                late(event["cost_usd"])

        self.trace = Trace(
            services.traces / f"{self.trace_id}.jsonl",
            listener=hear,
            trace_id=self.trace_id,
        )
        self.confirm = DeferringConfirmer(services.pending, user, on_pending)
        self.agent = services.agent(user, self.confirm, fallback=fallback)

    def response(self, answer: Answer) -> AskResponse:
        return AskResponse(
            answer=answer.text,
            stop_reason=answer.stop_reason,
            steps=answer.steps,
            cost_usd=round(answer.cost_usd, 6),
            latency_s=round(answer.latency_s, 3),
            trace_id=self.trace_id,
            pending=self.confirm.kept,
            degraded=answer.degraded,
        )


def unavailable(trace_id: str) -> JSONResponse:
    return JSONResponse(
        ErrorOut(
            detail="The model is unavailable; try again later.", trace_id=trace_id
        ).model_dump(),
        status_code=503,
        headers={"Retry-After": str(RETRY_AFTER_S)},
    )


def broken(trace_id: str | None) -> JSONResponse:
    return JSONResponse(
        ErrorOut(detail="Internal error.", trace_id=trace_id).model_dump(),
        status_code=500,
    )


def internal_error(trace_id: str) -> bytes:
    return (
        ErrorOut(detail="Internal error.", trace_id=trace_id).model_dump_json().encode()
    )


def sse(kind: str, data) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# The app


async def start(settings: Settings) -> Services:
    """The services of a process, the API's or the worker's."""
    config = AgentConfig.load(settings.config)
    client = anthropic.AsyncAnthropic(
        timeout=config.timeout_s, max_retries=config.max_retries
    )
    retriever = await asyncio.to_thread(search_models)
    redis = ArqRedis.from_url(settings.redis_url)
    return Services(
        config,
        client,
        retriever,
        ApprovalQueue(),
        NoteStore(),
        PendingActions(),
        Limits(
            redis,
            settings.rate_limit_per_min,
            settings.daily_budget_usd,
            config.limits.max_usd,
        ),
        AnswerCache(redis, settings.cache_ttl_s),
        redis,
        local=(
            OllamaModel(settings.fallback_model, settings.ollama_host)
            if settings.fallback_model
            else None
        ),
    )


async def stop(services: Services) -> None:
    await services.client.close()
    if services.local:
        await services.local.client.aclose()
    await services.jobs.aclose()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.api_keys:
        logging.getLogger("uvicorn.error").warning(
            "API_KEYS is empty: every request will get 401. Set it in .env."
        )
    app.state.services = await start(settings)
    yield
    await stop(app.state.services)


def request_trace_id() -> str:
    """The trace id of the request running (`TraceIds`), or a new one outside of it."""
    return TRACE_ID.get() or new_trace_id()


def job_trace_id(job_id: str, job_try: int) -> str:
    return f"{job_id}-{job_try}"


def job_out(
    job_id: str, kwargs: dict, status: JobStatus, result, job_try: int | None = None
) -> JobOut:
    """What a client is told of a job; `result` is what the worker returned, or the
    exception it failed with, at its try `job_try`."""
    out = JobOut(
        id=job_id,
        status="queued",
        lease_id=kwargs["lease_id"],
        submit=kwargs["submit"],
    )
    if status == JobStatus.in_progress:
        out.status = "in_progress"
    elif status == JobStatus.complete:
        if isinstance(result, dict) and result["status"] == "complete":
            out.status, out.result = "complete", AskResponse(**result["result"])
        elif isinstance(result, dict):
            out.status, out.detail = "failed", result["detail"]
            out.trace_id = result["trace_id"]
        elif isinstance(result, TimeoutError):
            out.status, out.detail = "failed", "The check took too long."
            out.trace_id = job_trace_id(job_id, job_try) if job_try else None
        elif isinstance(result, JobExecutionFailed):
            out.status = "failed"
            out.detail = "The worker stopped during every try; start the check again."
        else:
            out.status, out.detail = "failed", "Internal error."
    return out


def create_app(lifespan=lifespan) -> FastAPI:
    """`lifespan` makes the services; the tests give their own."""
    app = FastAPI(title="Lease red flag agent", lifespan=lifespan)
    # A request that breaks: 500 with its trace id only, the details in the log.
    app.add_middleware(TraceIds, error=internal_error)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    async def collected(services: Services) -> bytes:
        """The metrics of the API and its workers, read now."""
        workers = {}
        try:  # here, not in a thread: the pool the tools share may be full
            metrics.TRACES_BYTES.set(retention.size(services.traces))
        except OSError as e:
            log.warning("The traces could not be measured: %s", e)
        try:
            metrics.QUEUE_DEPTH.set(await services.jobs.zcard(default_queue_name))
            metrics.BUDGET_SPENT.set(await services.limits.spent_today())
            workers = await metrics.snapshots(services.jobs)
        except (RedisError, OSError) as e:  # the API's own metrics all the same
            log.warning("Redis unavailable for the metrics: %s", e)
        return metrics.exposition(workers)

    @app.get("/metrics", response_class=PlainTextResponse)
    async def prometheus(services: ServicesDep) -> PlainTextResponse:
        """The metrics of the API and its workers, for Prometheus: no key, since no
        metric holds a user or a key (`api/metrics.py`)."""
        return PlainTextResponse(
            await collected(services), media_type=CONTENT_TYPE_LATEST
        )

    @app.get("/stats")
    async def summary(services: ServicesDep) -> dict:
        """A few sums of the metrics for the demo page; no key, as `/metrics`."""
        return metrics.stats((await collected(services)).decode())

    @app.get("/alerts")
    async def held_alerts(
        settings: Annotated[Settings, Depends(get_settings)],
        transport: Annotated[
            httpx.AsyncBaseTransport | None, Depends(alerts.transport)
        ],
    ) -> dict:
        """The alerts pending or firing in Prometheus (`PROMETHEUS_URL`), for the
        demo page; no key, as `/stats`: an alert holds no user and no key."""
        return await alerts.read(settings.prometheus_url, transport)

    @app.get("/demo", response_class=HTMLResponse)
    async def demo() -> HTMLResponse:
        """A page to try the API by hand: the key is typed in and kept by the page
        alone, and every request goes to the endpoints above."""
        return HTMLResponse(
            DEMO.read_text(encoding="utf-8"),
            headers={"Content-Security-Policy": DEMO_POLICY},
        )

    @app.post(
        "/ask",
        responses={
            400: {"model": ErrorOut},
            401: {"model": ErrorOut},
            429: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    async def ask(
        body: AskRequest,
        caller: Admitted,
        services: ServicesDep,
    ) -> AskResponse:
        if refused := await instructions(services, caller, body.question):
            return refused
        key, hit = await from_cache(services, caller, body.question)
        if hit:
            return hit
        spend = await reserve(services, caller)
        run = None
        try:
            run = await asyncio.to_thread(
                Run,
                services,
                caller.user,
                late=late_costs(services, spend),
                fallback=True,
            )
            answer = await run.agent.arun(body.question, run.trace)
        except Exception:  # the client gets the trace id, the log the details
            log.exception("Internal error")
            metrics.INTERNAL_ERRORS.labels("/ask").inc()
            return broken(run.trace_id if run else None)
        finally:
            await settle(services, spend, run)
        response = await keep(services, key, run, answer)
        if answer.stop_reason == StopReason.MODEL_ERROR:
            return unavailable(run.trace_id)
        return response

    @app.post(
        "/ask/stream",
        responses={
            400: {"model": ErrorOut},
            401: {"model": ErrorOut},
            429: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    async def ask_stream(
        body: AskRequest,
        caller: Admitted,
        services: ServicesDep,
    ) -> StreamingResponse:
        if refused := await instructions(services, caller, body.question):
            return refused
        key, hit = await from_cache(services, caller, body.question)
        if hit:

            async def replay():
                yield sse("text", {"step": hit.steps, "text": hit.answer})
                yield sse("done", hit.model_dump(mode="json"))

            return StreamingResponse(
                replay(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache"},  # X-Trace-Id: `TraceIds`
            )
        spend = await reserve(services, caller)
        events: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def emit(kind: str | None, data=None) -> None:
            # A tool with a side effect runs in a worker thread and may emit too.
            loop.call_soon_threadsafe(events.put_nowait, (kind, data))

        def listener(event: dict) -> None:
            if event["kind"] == "tool":
                emit(
                    "tool",
                    {
                        "step": event["step"],
                        "name": event["name"],
                        "ok": not event["is_error"],
                    },
                )

        try:
            run = await asyncio.to_thread(
                Run,
                services,
                caller.user,
                listener,
                lambda out: emit("pending", out.model_dump()),
                late_costs(services, spend),
                fallback=True,
            )
        except BaseException:
            await settle(services, spend, None)
            raise

        async def work() -> None:
            try:
                answer = await run.agent.arun(
                    body.question,
                    run.trace,
                    on_text=lambda step, text: emit(
                        "text", {"step": step, "text": text}
                    ),
                )
                response = await keep(services, key, run, answer)
                if answer.stop_reason == StopReason.MODEL_ERROR:
                    emit(
                        "error",
                        {
                            "status": 503,
                            "detail": "The model is unavailable; try again later.",
                            "retry_after_s": RETRY_AFTER_S,
                            "trace_id": run.trace_id,
                        },
                    )
                else:
                    emit("done", response.model_dump(mode="json"))
            except Exception:  # the client gets the trace id, the log the details
                log.exception("Internal error")
                metrics.INTERNAL_ERRORS.labels("/ask/stream").inc()
                emit(
                    "error",
                    {
                        "status": 500,
                        "detail": "Internal error.",
                        "trace_id": run.trace_id,
                    },
                )
            finally:
                await settle(services, spend, run)
                emit(None)

        task = asyncio.create_task(work())

        async def stream():
            try:
                while True:
                    kind, data = await events.get()
                    if kind is None:
                        break
                    yield sse(kind, data)
            finally:
                # The client went away: the request stops. A tool with a side effect
                # is shielded, so it is never cut halfway.
                if not task.done():
                    task.cancel()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},  # X-Trace-Id: `TraceIds`
        )

    @app.post(
        "/checks",
        status_code=202,
        responses={
            401: {"model": ErrorOut},
            404: {"model": ErrorOut},
            429: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    async def check(
        body: CheckRequest,
        caller: Admitted,
        services: ServicesDep,
    ) -> JobOut:
        try:  # a lease the user may read, before anything is spent
            await asyncio.to_thread(
                services.registry(caller.user).summary, body.lease_id
            )
        except TransientError:
            raise HTTPException(
                503,
                "The lease registry is unavailable; try again later.",
                headers={"Retry-After": str(RETRY_AFTER_S)},
            ) from None
        except ToolError:
            raise HTTPException(
                404, f"No lease {body.lease_id} you may read."
            ) from None
        spend = await reserve(services, caller)
        job_id = uuid.uuid4().hex
        kwargs = {
            "user": caller.user,
            "key": key_hash(caller.api_key),  # for the reserve of a second try
            "lease_id": body.lease_id,
            "submit": body.submit,
            "spend": spend,
        }
        try:
            await services.jobs.enqueue_job(
                CHECK,
                _job_id=job_id,
                _expires=datetime.timedelta(hours=JOB_EXPIRES_H),
                **kwargs,
            )
        except (RedisError, OSError) as e:
            await settle(services, spend, None)
            raise refused(no_redis(e)) from None
        # The request's trace id and the job's, which the worker's lines carry.
        log.info("check queued", extra={"job_id": job_id, "lease_id": body.lease_id})
        return job_out(job_id, kwargs, JobStatus.queued, None)

    @app.get(
        "/jobs/{job_id}",
        responses={
            401: {"model": ErrorOut},
            404: {"model": ErrorOut},
            503: {"model": ErrorOut},
        },
    )
    async def job(job_id: str, user: CurrentUser, services: ServicesDep) -> JobOut:
        """A job of the caller's; another user's is not found."""
        job = Job(job_id, services.jobs)
        try:
            # The status first: a job that ends in between is then still found
            # with its result.
            status = await job.status()
            info = await job.info()
        except (RedisError, OSError) as e:
            raise refused(no_redis(e)) from None
        if info is None or info.kwargs.get("user") != user:
            raise HTTPException(404, f"No job {job_id} of yours.")
        result = getattr(info, "result", None)
        return job_out(job_id, info.kwargs, status, result, info.job_try)

    @app.get("/confirmations", responses={401: {"model": ErrorOut}})
    async def confirmations(
        user: CurrentUser,
        services: ServicesDep,
    ) -> list[ConfirmationOut]:
        waiting = await asyncio.to_thread(services.pending.waiting, user)
        return [ConfirmationOut(**a.public()) for a in waiting]

    @app.post(
        "/confirmations/{action_id}",
        responses={
            401: {"model": ErrorOut},
            404: {"model": ErrorOut},
            409: {"model": ErrorOut},
        },
    )
    async def decide(
        action_id: str,
        body: Decision,
        user: CurrentUser,
        services: ServicesDep,
    ) -> ConfirmationOut:
        try:
            action = await asyncio.to_thread(
                services.pending.decide,
                action_id,
                user,
                body.approve,
                services.queue,
                services.notes,
            )
        except NotFound:
            raise HTTPException(404, f"No action {action_id} waits for you.") from None
        except Decided as e:
            if e.status == EXPIRED:
                detail = (
                    f"{action_id} has expired: ask the agent to check the lease again."
                )
            else:
                detail = f"{action_id} is {e.status} already."
            raise HTTPException(409, detail) from None
        return ConfirmationOut(**action.public())

    return app


def host() -> str:
    """Where the server listens: this machine only, unless `API_HOST` says otherwise
    (`0.0.0.0` in a container, whose port compose opens to this machine only)."""
    return os.environ.get("API_HOST") or "127.0.0.1"


def main() -> None:  # pragma: no cover - started by make api
    import uvicorn

    try:
        get_settings()
    except (UnknownUser, BadKey) as e:
        raise SystemExit(f"API_KEYS: {e}") from None
    except ValidationError as e:  # TRACE_KEEP_DAYS under two days, a bad number
        raise SystemExit(f"Settings: {e}") from None
    uvicorn.run(
        create_app(), host=host(), port=8000, log_config=logs.config(), access_log=False
    )


app = create_app()

if __name__ == "__main__":
    main()
