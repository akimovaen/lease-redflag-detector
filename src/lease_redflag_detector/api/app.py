"""The lawyer's agent over HTTP (stage 4).

    make api                                 uvicorn on http://127.0.0.1:8000, /docs

- `POST /ask`: a question, the answer as JSON;
- `POST /ask/stream`: the same as server-sent events: `text` (the step and a piece of
  text as the model writes it; a text before tool calls is not the answer), `tool`
  (a tool call ended, and whether it failed), `pending` (an action waits for the
  lawyer), then `done` (what `/ask` returns) or `error`;
- `GET /confirmations`, `POST /confirmations/{id}`: the actions that wait for the
  lawyer, and her answer;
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
id, no details. An action waits for the lawyer 48 hours, then expires (409).
"""

import asyncio
import json
import logging
import os
import threading
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import anthropic
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from lease_redflag_detector.agent.confirm import Pending
from lease_redflag_detector.agent.loop import Agent, AgentConfig, Answer, StopReason
from lease_redflag_detector.agent.memory import NoteStore
from lease_redflag_detector.agent.pending import (
    EXPIRED,
    Decided,
    NotFound,
    PendingActions,
)
from lease_redflag_detector.agent.queue import ApprovalQueue
from lease_redflag_detector.agent.registry_client import RegistryClient
from lease_redflag_detector.agent.toolset import build_toolbox, search_models
from lease_redflag_detector.agent.trace import Trace
from lease_redflag_detector.agent.users import UnknownUser, get_user

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs" / "agent-haiku-v4.toml"
TRACES = ROOT / "data" / "agent" / "traces"
RETRY_AFTER_S = 30  # when the model is unavailable


# Settings


class Settings(BaseModel):
    api_keys: dict[str, str]  # key → user
    config: Path = CONFIG

    @classmethod
    def from_env(cls) -> "Settings":
        """`API_KEYS="key:user,key:user"`; every user must be in configs/users.toml."""
        load_dotenv(ROOT / ".env")
        keys = {}
        for pair in filter(None, os.environ.get("API_KEYS", "").split(",")):
            key, _, user = pair.strip().partition(":")
            get_user(user)  # UnknownUser for a user not in configs/users.toml
            keys[key] = user
        return cls(api_keys=keys)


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


class Decision(BaseModel):
    approve: bool


class ConfirmationOut(BaseModel):
    id: str
    tool: str
    question: str
    status: str  # waiting, applying, approved, declined, failed, expired
    result: dict | None
    created_at: str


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
        traces: Path = TRACES,
    ):
        self.config = config
        self.client = client
        self.retriever = retriever
        self.queue = queue
        self.notes = notes
        self.pending = pending
        self.traces = traces
        self.registries: dict[str, RegistryClient] = {}
        self.lock = threading.Lock()

    def registry(self, user: str) -> RegistryClient:
        with self.lock:
            if user not in self.registries:
                self.registries[user] = RegistryClient(user=user)
            return self.registries[user]

    def agent(self, user: str, confirm: "DeferringConfirmer") -> Agent:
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
        return Agent.from_config(config, tools, client=self.client)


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
    settings: Annotated[Settings, Depends(get_settings)],
    x_api_key: Annotated[str | None, Header()] = None,
) -> str:
    user = settings.api_keys.get(x_api_key or "")
    if user is None:
        raise HTTPException(401, "A valid X-API-Key header is needed.")
    return user


CurrentUser = Annotated[str, Depends(current_user)]
ServicesDep = Annotated[Services, Depends(get_services)]


class Run:
    """One request: its trace, its confirmer and its agent."""

    def __init__(
        self,
        services: Services,
        user: str,
        listener: Callable[[dict], None] | None = None,
        on_pending: Callable[[PendingOut], None] | None = None,
    ):
        self.trace_id = uuid.uuid4().hex
        self.trace = Trace(
            services.traces / f"{self.trace_id}.jsonl", listener=listener
        )
        self.confirm = DeferringConfirmer(services.pending, user, on_pending)
        self.agent = services.agent(user, self.confirm)

    def response(self, answer: Answer) -> AskResponse:
        return AskResponse(
            answer=answer.text,
            stop_reason=answer.stop_reason,
            steps=answer.steps,
            cost_usd=round(answer.cost_usd, 6),
            latency_s=round(answer.latency_s, 3),
            trace_id=self.trace_id,
            pending=self.confirm.kept,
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


def sse(kind: str, data) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# The app


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.api_keys:
        logging.getLogger("uvicorn.error").warning(
            "API_KEYS is empty: every request will get 401. Set it in .env."
        )
    config = AgentConfig.load(settings.config)
    client = anthropic.AsyncAnthropic(
        timeout=config.timeout_s, max_retries=config.max_retries
    )
    retriever = await asyncio.to_thread(search_models)
    app.state.services = Services(
        config, client, retriever, ApprovalQueue(), NoteStore(), PendingActions()
    )
    yield
    await client.close()


def create_app() -> FastAPI:
    app = FastAPI(title="Lease red flag agent", lifespan=lifespan)

    @app.exception_handler(Exception)
    async def internal_error(request: Request, exc: Exception) -> JSONResponse:
        return broken(None)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok"}

    @app.post(
        "/ask",
        responses={401: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    )
    async def ask(
        body: AskRequest,
        user: CurrentUser,
        services: ServicesDep,
    ) -> AskResponse:
        run = await asyncio.to_thread(Run, services, user)
        try:
            answer = await run.agent.arun(body.question, run.trace)
        except Exception:  # noqa: BLE001 - the client gets the trace id, not details
            return broken(run.trace_id)
        if answer.stop_reason == StopReason.MODEL_ERROR:
            return unavailable(run.trace_id)
        return run.response(answer)

    @app.post("/ask/stream", responses={401: {"model": ErrorOut}})
    async def ask_stream(
        body: AskRequest,
        user: CurrentUser,
        services: ServicesDep,
    ) -> StreamingResponse:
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

        run = await asyncio.to_thread(
            Run,
            services,
            user,
            listener,
            lambda out: emit("pending", out.model_dump()),
        )

        async def work() -> None:
            try:
                answer = await run.agent.arun(
                    body.question,
                    run.trace,
                    on_text=lambda step, text: emit(
                        "text", {"step": step, "text": text}
                    ),
                )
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
                    emit("done", run.response(answer).model_dump(mode="json"))
            except Exception:  # noqa: BLE001 - the client gets the trace id
                emit(
                    "error",
                    {
                        "status": 500,
                        "detail": "Internal error.",
                        "trace_id": run.trace_id,
                    },
                )
            finally:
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
                # runs in the loop's own thread, so it is never cut halfway.
                if not task.done():
                    task.cancel()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Trace-Id": run.trace_id},
        )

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


def main() -> None:  # pragma: no cover - started by make api
    import uvicorn

    try:
        get_settings()
    except UnknownUser as e:
        raise SystemExit(f"API_KEYS: {e}") from None
    uvicorn.run(create_app(), host="127.0.0.1", port=8000)


app = create_app()

if __name__ == "__main__":
    main()
