"""The agent loop: the model answers or asks for tools, the code runs them, repeat.

The model decides which tools to call and when to answer; the code only runs the
calls and keeps the request within its limits (`Limits`): steps, dollars, and time per
tool call and per request. A limit is checked before each model call, not after, so
the last call is always left for the answer: when a limit is near, the model gets the
stop prompt and a call in which no tool can be chosen, and answers with what it has.
The request then stops with that limit as its reason, not silently.

The budget counts every model call, including those a tool makes itself (a tool
reports its own cost). The next call is estimated to cost at least as much as the
last one, since the history only grows; a call with tools runs only if the answer
after it still fits. A tool's own cost is known only after it runs, so a request may
go over its budget by one tool call and the final answer.

The loop is asynchronous (`arun`), so that one process serves many requests at once:
the model is called with the async client, and the tools, which are synchronous (the
search computes on the CPU, the redline calls its own model), run in worker threads.
`run` is the same loop for the terminal and the evals, on the agent's own event loop.
While a text is being written, `on_text` gets its pieces as they come, with the step
they belong to: a text before tool calls is not the answer.

A tool with a side effect runs in a worker thread too, but shielded: nothing cancels
it halfway, not a time limit and not a client that went away, so it is never cut
between asking and acting; if the request is cancelled meanwhile, the tool still ends,
unseen by the request. In the terminal it asks the lawyer and waits for her; a server
must not wait so, so its confirmation is a request of its own and the tool only keeps
the action (`confirm.ask`).

A model call cut by a time limit has still cost what the API counted before the cut:
the input, once the answer has started, and the output reported so far. The model
reports it as it streams (`Usage`), and the trace charges it to the request.

A failing tool never stops the loop: an exception or a timeout goes back to the model
as text, and the model decides what to do next. Python cannot kill a thread, so a
timed-out tool keeps running in the background; its result is dropped, but not its
cost: when such a thread ends, after a timeout or after the request was cancelled,
what it spent is charged to the trace as `tool_after_stop` (a redline calls a model of
its own). Whoever counts the money of the request hears it from the trace. A tool with a
side effect therefore has no time limit of its own: it must not act after the model
was told it had not, and it asks the lawyer to confirm.

Every failed tool call has a kind (`ToolResult.error_kind`). Only a transient failure
(a timeout, 429, 503) of a tool marked `retry_safe` is repeated, with exponential
backoff or the pause the service asked for, and only while the time and budget of the
request leave room for it. A wrong result format, invalid arguments or an expected
error would fail the same way again, and a tool with a side effect could act twice.
When the retries run out, or the time, budget or the pause the service asks for leave
no room for another one, the model is told the tool is unavailable; what to do then is
in the system prompt. Every retry is in the trace.

Time works the same way: a model call with tools gets the time left minus the reserve
for the answer, and if it runs out, the next call is the final one with the reserve.
A request runs over its timeout only if the final call itself needs the whole reserve
after an earlier step overran. The API client repeats a failed model call only as many
times as fit in that call's time: a repeat that outlived it would still be paid for,
unseen by the budget.

A model without a price is refused (`require_price`): its calls would cost nothing to
the budget, and the budget limit would never stop a request.

The question is masked first (`guardrails/pii.py`): the model, the trace and whoever
keeps the conversation get it without phones, tax numbers and the like, and the trace
says which kinds were masked (`pii`). `Answer.question` is the masked question.

A question that orders the model to drop its instructions or to show them
(`guardrails/injection.py`, `BLOCKING`) is refused before the model is called: the
request stops as `blocked`, at no cost; other kinds found in a question are only
noted. A tool's result in which such text is found, or a text the tool gave its own
model (`ToolResult.read`: the lease of `extract_red_flags`, the sources of
`draft_redline`), reaches the model with a warning before it (`ToolResult.warning`);
the result is kept whole, since the lawyer must see what the document says, and the
trace keeps it as the tool returned it. The answer is checked last
(`guardrails/output.py`): it loses its images, which a page would load by itself, and
every lease it names that the user may not see; personal data in it is masked. Each
is a `guardrail` event in the trace. The text streamed while the model writes
(`on_text`) is checked the same way, a whole line at a time (`Lines`): a piece of a
line could hold half a lease number or half a phone.
"""

import asyncio
import inspect
import threading
import time
import tomllib
import weakref
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import anthropic
from pydantic import BaseModel

from lease_redflag_detector.agent.trace import Trace
from lease_redflag_detector.extraction.extractor import load_prompt
from lease_redflag_detector.extraction.metrics import cache_tokens, cost_of, cost_usd
from lease_redflag_detector.guardrails.injection import BLOCKING, scan, texts, warning
from lease_redflag_detector.guardrails.output import (
    leases,
    strip_images,
    unknown_leases,
)
from lease_redflag_detector.guardrails.pii import mask


class StopReason(StrEnum):
    FINAL = "final"
    MAX_STEPS = "max_steps"
    BUDGET = "budget"
    TIMEOUT = "timeout"
    MODEL_ERROR = "model_error"
    BLOCKED = "blocked"  # the question looks like an instruction to the model


# How the stop prompt names each limit.
LIMIT_NAMES = {
    StopReason.MAX_STEPS: "the step limit",
    StopReason.BUDGET: "the budget",
    StopReason.TIMEOUT: "the time limit",
}

# Kinds of tool failure that may pass if the call is repeated.
RETRYABLE = {"transient", "timeout"}
UNAVAILABLE = (
    "{name} is unavailable: {error} Attempts: {attempts}; it cannot be retried within "
    "this request."
)

# Shown to the lawyer when the model gave no answer at all.
NO_ANSWER = "Запит не завершено ({reason}), відповіді немає. Спробуйте звузити питання."
# Put before an answer the local model gave a step of (`agent/fallback.py`).
DEGRADED = (
    "Claude зараз недоступний, тому відповідь дала резервна локальна модель: вона "
    "слабша і не робить повної перевірки договору. Перевірте відповідь уважно або "
    "повторіть питання пізніше.\n\n"
)
# Given instead of an answer to a question that looks like an instruction to the model.
BLOCKED_ANSWER = (
    "Питання схоже на інструкцію для моделі ({kinds}), тож я його не виконую. "
    "Сформулюйте, будь ласка, питання про договір, політику чи документ."
)
# The longest pause of the API client between two attempts (anthropic MAX_RETRY_DELAY).
CLIENT_BACKOFF_S = 8.0


def require_price(model: str) -> None:
    if cost_usd(model, 0, 0) is None:
        raise ValueError(
            f"No price for {model} in extraction/metrics.py: its calls would not "
            "count toward the budget of a request."
        )


def client_retries(timeout: float, attempt_s: float, max_retries: int) -> int:
    """How many repeats of a model call of `attempt_s` seconds fit in `timeout`, with
    the client's longest pause before each."""
    fit = int((timeout + CLIENT_BACKOFF_S) // (attempt_s + CLIENT_BACKOFF_S)) - 1
    return max(0, min(max_retries, fit))


class Limits(BaseModel):
    max_steps: int = 8  # model calls per request, the final answer included
    max_usd: float = 0.05
    tool_timeout_s: float = 20
    request_timeout_s: float = 120
    reserve_s: float = 15  # time kept for the final answer


class Retries(BaseModel):
    max_attempts: int = 3  # the first call included
    backoff_s: float = 1.0  # doubled after every failed attempt
    max_backoff_s: float = 8.0  # a longer pause asked by a service: no retry


class AgentConfig(BaseModel):
    """Model, prompts and limits of the agent, loaded from `configs/agent-*.toml`."""

    name: str
    model: str
    prompt: str  # the system prompt
    stop_prompt: str
    extraction: str  # config of the stage 1 extractor
    redline: str  # config of the stage 2 redline generator
    user: str = (
        "lawyer"  # who the agent works for (configs/users.toml); AS_USER= at start
    )
    max_tokens: int = 4000
    timeout_s: float = 60
    max_retries: int = 2
    limits: Limits = Limits()
    retries: Retries = Retries()
    # Anthropic's prompt cache (`cached`): the system prompt with the tools, and the
    # history, each step reading what the steps before it wrote.
    prompt_cache: bool = False
    # The tool calls of a step run at once (`Agent.run_tools`) when none of them
    # has a side effect.
    parallel_tools: bool = False
    sampling: dict[str, str | float | int] = {}

    @classmethod
    def load(cls, path: Path) -> "AgentConfig":
        return cls.model_validate(tomllib.loads(path.read_text()))


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    cost_usd: float = 0.0  # model calls the tool made itself
    # Why a call failed: transient, timeout, schema, invalid_args, tool_error, denied,
    # unknown_tool, exception, not_run; None if it did not.
    error_kind: str | None = None
    retry_after: float | None = None  # the pause a service asked for, seconds
    attempts: int = 1
    # Texts the tool gave a model of its own (a lease, sources): checked for
    # instructions like its result, since the agent's model never sees them.
    read: list[str] = field(default_factory=list)
    # Put before the content for the model when an instruction was found in it.
    warning: str | None = None
    # The tool's own model calls (`Priced.calls`), written to the trace after it.
    calls: list[dict] = field(default_factory=list)


@dataclass
class Reply:
    text: str
    tool_calls: list[ToolCall]
    content: list[dict]  # the assistant message as sent back in the history
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str | None = None
    cache_write_tokens: int = 0  # written to the prompt cache
    cache_read_tokens: int = 0  # read from it
    model: str | None = None  # the model that answered, if not the agent's own
    fallback: str | None = None  # why the local model answered (`agent/fallback.py`)
    # The tokens Claude's failed call was counted for before the local model answered:
    # input, output, written to the cache, read from it.
    failed_usage: tuple[int, int, int, int] = (0, 0, 0, 0)


# Gets the step and each piece of text the model writes, as it comes; may be a
# coroutine function. The model itself is given only the piece.
OnText = Callable[[int, str], Any]


@dataclass
class Usage:
    """The tokens of a model call as the stream reports them, while it runs."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0


class Model(Protocol):
    """A model is called with `acall`; one with only a synchronous `call` of the same
    arguments but `on_text` and `usage` (the fakes of the tests) is run in a worker
    thread."""

    name: str
    errors: tuple[type[Exception], ...]

    async def acall(
        self,
        system: str,
        messages: list[dict],
        tools: list[dict],
        final_only: bool,
        timeout: float,
        on_text: Callable[[str], Any] | None = None,
        usage: Usage | None = None,
    ) -> Reply: ...


class Toolbox(Protocol):
    def schemas(self) -> list[dict]: ...

    def timeout_s(self, name: str) -> float | None: ...  # None: the default

    def retry_safe(self, name: str) -> bool: ...

    def side_effect(self, name: str) -> bool: ...

    def start_request(self) -> None: ...

    def execute(self, call: ToolCall) -> ToolResult: ...


@dataclass
class Answer:
    text: str
    stop_reason: StopReason
    steps: int
    cost_usd: float
    latency_s: float
    trace: Trace = field(repr=False)
    question: str  # as the model got it, masked
    degraded: bool = False  # a step was answered by the local model


class AnthropicModel:
    """Claude through the Anthropic API, streamed. Rate limits, server errors and
    timeouts of the model are retried by the SDK client before the stream starts; what
    is left is `errors`. The API makes one client when it starts and passes it to every
    agent (`client`); an agent made without one makes its own."""

    errors = (anthropic.APIError,)

    def __init__(
        self, config: AgentConfig, client: anthropic.AsyncAnthropic | None = None
    ) -> None:
        require_price(config.model)
        self.name = config.model
        self.config = config
        self.client = client or anthropic.AsyncAnthropic(
            timeout=config.timeout_s, max_retries=config.max_retries
        )

    async def acall(
        self, system, messages, tools, final_only, timeout, on_text=None, usage=None
    ) -> Reply:
        attempt_s = min(timeout, self.config.timeout_s)
        retries = client_retries(timeout, attempt_s, self.config.max_retries)
        extra = {}
        if tools:
            # The history may hold tool calls, so the tools stay defined even when
            # none may be chosen.
            extra["tools"] = tools
            extra["tool_choice"] = {"type": "none" if final_only else "auto"}
        if self.config.sampling:
            extra["output_config"] = self.config.sampling
        if self.config.prompt_cache:
            system, messages = cached(system, messages)
        async with self.client.with_options(max_retries=retries).messages.stream(
            model=self.config.model,
            max_tokens=self.config.max_tokens,
            system=system,
            messages=messages,
            timeout=attempt_s,
            **extra,
        ) as stream:
            async for event in stream:
                if event.type == "message_start" and usage:
                    usage.input_tokens = event.message.usage.input_tokens
                    usage.cache_write_tokens, usage.cache_read_tokens = cache_tokens(
                        event.message.usage
                    )
                elif event.type == "message_delta" and usage:
                    usage.output_tokens = event.usage.output_tokens
                elif event.type == "text" and on_text:
                    await maybe_await(on_text(event.text))
            response = await stream.get_final_message()
        return Reply(
            text="".join(b.text for b in response.content if b.type == "text"),
            tool_calls=[
                ToolCall(b.id, b.name, b.input)
                for b in response.content
                if b.type == "tool_use"
            ],
            content=[
                b.model_dump(mode="json", exclude_none=True) for b in response.content
            ],
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            stop_reason=response.stop_reason,
            cache_write_tokens=cache_tokens(response.usage)[0],
            cache_read_tokens=cache_tokens(response.usage)[1],
        )


async def maybe_await(value):
    """The value, awaited if it is awaitable: a callback may be a coroutine function."""
    return await value if inspect.isawaitable(value) else value


async def within(awaitable, timeout: float):
    """Await with a time limit; TimeoutError when it runs out. Work in a worker thread
    goes on after it, unseen."""
    return await asyncio.wait_for(awaitable, max(timeout, 0))


class Lines:
    """The pieces of the model's text passed on a whole line at a time, each line
    cleaned (`clean`); what is left of the last line goes with `flush`, at the end of
    the model call. Returns what `out` returns, which may be awaited."""

    def __init__(self, out: Callable[[str], Any], clean: Callable[[str], str]):
        self.out = out
        self.clean = clean
        self.held = ""

    def __call__(self, piece: str):
        head, newline, tail = (self.held + piece).rpartition("\n")
        if not newline:
            self.held = tail
            return None
        self.held = tail
        return self.out(self.clean(head + newline))

    def flush(self):
        text, self.held = self.held, ""
        return self.out(self.clean(text)) if text else None


CACHE = {"type": "ephemeral"}  # Anthropic's prompt cache, five minutes
PARALLEL_TOOLS = 4  # tool calls of one step at once, at most


def cached(system: str, messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """The system prompt and the messages with two marks of the prompt cache: the
    end of the system prompt, which the tools come before, so that every request
    reads them; and the end of the last message, so that each step reads the
    history the steps before it wrote. The messages are copied, not changed."""
    system_blocks = [{"type": "text", "text": system, "cache_control": CACHE}]
    if not messages:
        return system_blocks, messages
    last = dict(messages[-1])
    content = last["content"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    last["content"] = [*content[:-1], {**content[-1], "cache_control": CACHE}]
    return system_blocks, [*messages[:-1], last]


def add_text(message: dict, text: str) -> None:
    """Append a text block to a user message (after its tool results, if any)."""
    content = message["content"]
    if isinstance(content, str):
        content = [{"type": "text", "text": content}]
    message["content"] = [*content, {"type": "text", "text": text}]


class Agent:
    def __init__(
        self,
        model: Model,
        tools: Toolbox,
        system: str,
        limits: Limits,
        stop_prompt: str,
        retries: Retries | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        user: str | None = None,
        parallel_tools: bool = False,
    ) -> None:
        self.user = user  # who the agent works for, recorded in the trace
        self.model = model
        self.tools = tools
        self.system = system
        self.limits = limits
        self.stop_prompt = stop_prompt
        self.retries = retries or Retries()
        self.clock = clock
        self.sleep = sleep
        self.parallel_tools = parallel_tools
        self.runner: asyncio.Runner | None = None  # the event loop of `run`

    @classmethod
    def from_config(
        cls,
        config: AgentConfig,
        tools: Toolbox,
        client: anthropic.AsyncAnthropic | None = None,
    ) -> "Agent":
        return cls(
            AnthropicModel(config, client),
            tools,
            load_prompt(config.prompt),
            config.limits,
            load_prompt(config.stop_prompt),
            config.retries,
            user=config.user,
            parallel_tools=config.parallel_tools,
        )

    def run(
        self,
        question: str,
        trace: Trace | None = None,
        history: list[dict] | None = None,
        context: str = "",
    ) -> Answer:
        """`arun` for the terminal and the evals. The event loop is the agent's own and
        is kept between questions, since the async client keeps its connections on
        it; the evals run tasks in threads, each with its own agent."""
        if self.runner is None:
            self.runner = asyncio.Runner()
            weakref.finalize(self, close_quietly, self.runner)
        return self.runner.run(self.arun(question, trace, history, context))

    async def arun(
        self,
        question: str,
        trace: Trace | None = None,
        history: list[dict] | None = None,
        context: str = "",
        on_text: OnText | None = None,
    ) -> Answer:
        """Answer `question`. In a conversation (`chat.py`), `history` holds the
        earlier questions and answers as messages and `context` a summary of what is
        older still, added to the system prompt; the limits apply to this question.
        `on_text` gets the step and the text of the model as it is written."""
        trace = trace or Trace()
        history = history or []
        start = self.clock()
        deadline = start + self.limits.request_timeout_s
        question, found = mask(question)
        first = len(trace.events)  # a conversation's trace holds the earlier questions
        trace.add(
            "request",
            question=question,
            pii=dict(found) or None,
            user=self.user,
            model=self.model.name,
            limits=self.limits.model_dump(),
            retries=self.retries.model_dump(),
            # Failures injected on purpose (faults.py), if any.
            faults=getattr(self.tools, "faults", None),
            history_messages=len(history),
            context=context or None,
        )
        findings = scan(question)
        blocking = sorted({f.kind for f in findings} & BLOCKING)
        if findings:
            trace.add(
                "guardrail",
                where="question",
                kinds=sorted({f.kind for f in findings}),
                found=[f.text for f in findings],
                blocked=bool(blocking),
            )
        if blocking:
            text = BLOCKED_ANSWER.format(kinds=", ".join(blocking))
            latency = self.clock() - start
            trace.add(
                "stop",
                reason=StopReason.BLOCKED,
                steps=0,
                answer=text,
                cost_usd=0.0,
                latency_s=round(latency, 3),
            )
            return Answer(text, StopReason.BLOCKED, 0, 0.0, latency, trace, question)
        # The leases an answer may name: the ones the user sees, and the ones named in
        # the conversation; None when there is no registry to ask.
        allowed = await self.visible(trace)
        if allowed is not None:
            for message in [*history, {"role": "user", "content": question}]:
                if message.get("role") == "user" and isinstance(
                    message["content"], str
                ):
                    allowed |= leases(message["content"])
        self.tools.start_request()
        system = f"{self.system}\n\n{context}" if context else self.system
        messages = [*(dict(m) for m in history), {"role": "user", "content": question}]
        schemas = self.tools.schemas()
        tool_names = tuple(s["name"] for s in schemas)
        forced: StopReason | None = None
        estimate = 0.0  # cost of the last model call

        def clean(text: str) -> str:
            """A line of the stream, checked as the answer is (`finish`)."""
            text = strip_images(text)[0]
            if allowed is not None:
                text = unknown_leases(text, allowed)[0]
            return mask(text)[0]

        def finish(text: str, reason: StopReason, steps: int) -> Answer:
            latency = self.clock() - start
            text = text.strip() or NO_ANSWER.format(reason=reason)
            degraded = any(e["kind"] == "fallback" for e in trace.events[first:])
            if degraded:
                text = DEGRADED + text
            text, images = strip_images(text)
            unknown = []
            if allowed is not None:
                text, unknown = unknown_leases(text, allowed)
            text, found = mask(text)
            if images or unknown:
                trace.add(
                    "guardrail",
                    where="answer",
                    removed=images or None,
                    unknown_leases=unknown or None,
                )
            trace.add(
                "stop",
                reason=reason,
                steps=steps,
                answer=text,
                pii=dict(found) or None,
                cost_usd=round(trace.cost_usd, 6),
                latency_s=round(latency, 3),
                degraded=degraded or None,
            )
            return Answer(
                text, reason, steps, trace.cost_usd, latency, trace, question, degraded
            )

        for step in range(1, self.limits.max_steps + 1):
            forced = forced or self.limit(step, trace.cost_usd, estimate, deadline)
            if forced:
                add_text(
                    messages[-1], self.stop_prompt.format(reason=LIMIT_NAMES[forced])
                )
            began = self.clock()
            # A call with tools may not eat into the reserve; the final one gets it.
            if forced:
                timeout = max(deadline - began, self.limits.reserve_s)
            else:
                timeout = deadline - began - self.limits.reserve_s
            usage = Usage()
            lines = Lines(partial(on_text, step), clean) if on_text else None
            try:
                try:
                    reply = await within(
                        self.call_model(
                            system,
                            messages,
                            schemas,
                            bool(forced),
                            timeout,
                            lines,
                            usage,
                        ),
                        timeout,
                    )
                finally:
                    if lines:
                        await maybe_await(lines.flush())
            except TimeoutError:
                trace.charge(
                    "model_timeout",
                    cost_of(self.model.name, usage) or 0.0,
                    step=step,
                    final_only=bool(forced),
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_write_tokens=usage.cache_write_tokens,
                    cache_read_tokens=usage.cache_read_tokens,
                )
                if forced:
                    return finish("", StopReason.TIMEOUT, step)
                forced = StopReason.TIMEOUT
                continue
            except self.model.errors as e:
                trace.add(
                    "model_error",
                    step=step,
                    error=f"{type(e).__name__}: {e}",
                    # The HTTP status, if any: the SDK raises some 5xx (529,
                    # overloaded) as its general APIStatusError.
                    status=getattr(e, "status_code", None),
                )
                return finish("", StopReason.MODEL_ERROR, step)
            if reply.fallback:
                spent_in, spent_out, written, read = reply.failed_usage
                trace.charge(
                    "fallback",
                    cost_usd(self.model.name, spent_in, spent_out, written, read)
                    or 0.0,
                    step=step,
                    reason=reply.fallback,
                    model=reply.model,
                    input_tokens=spent_in,
                    output_tokens=spent_out,
                )
            event = trace.model_call(
                step,
                reply.model or self.model.name,
                reply,
                self.clock() - began,
                bool(forced),
            )
            estimate = event["cost_usd"]
            messages.append({"role": "assistant", "content": reply.content})
            if forced or not reply.tool_calls:
                return finish(reply.text, forced or StopReason.FINAL, step)

            results = await self.run_tools(
                reply.tool_calls, deadline, step, trace, estimate, tool_names
            )
            messages.append({"role": "user", "content": results})
        raise AssertionError("the last step always answers")  # pragma: no cover

    async def run_tools(
        self,
        calls: list[ToolCall],
        deadline: float,
        step: int,
        trace: Trace,
        estimate: float,
        tool_names: tuple[str, ...],
    ) -> list[dict]:
        """The results of a step's tool calls, in the order the model asked for them.

        With `parallel_tools`, calls that have no side effect run at once, up to
        `PARALLEL_TOOLS`: three redlines take the time of the longest, not the sum.
        A step with an action runs its calls one after another, as without it: an
        action may need what an earlier call of the step made. Each call is checked
        against the limits when it starts, so calls started together may go over the
        budget of the request by up to `PARALLEL_TOOLS` tools, not one. A call is
        traced as soon as it ends, in the order the calls end: a request stopped in
        the middle of a step still counts what the ended ones spent and did."""
        parallel = self.parallel_tools and not any(
            self.tools.side_effect(call.name) for call in calls
        )
        gate = asyncio.Semaphore(PARALLEL_TOOLS if parallel else 1)

        async def run(call: ToolCall) -> ToolResult:
            async with gate:
                began = self.clock()
                skipped = self.limit(
                    step, trace.cost_usd, estimate, deadline, tools=True
                )
                if skipped:
                    # Every tool call needs a result; the ones left are not run.
                    result = ToolResult(
                        f"Not run: {LIMIT_NAMES[skipped]} was reached.",
                        True,
                        error_kind="not_run",
                    )
                else:
                    result = await self.execute(call, deadline, step, trace, estimate)
                    await self.check(call, result, tool_names, step, trace)
                trace.tool_call(step, call, result, self.clock() - began)
                for inner in result.calls:  # part of the tool's cost, not added
                    trace.add("tool_model", step=step, name=call.name, **inner)
                return result

        if parallel:
            done = await asyncio.gather(*(run(call) for call in calls))
        else:
            done = [await run(call) for call in calls]
        return [
            {
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": (result.warning or "") + result.content,
                "is_error": result.is_error,
            }
            for call, result in zip(calls, done, strict=True)
        ]

    async def visible(self, trace: Trace) -> set[str] | None:
        """The leases the user's search shows, awaited, with no thread of the pool
        the tools share (`RegistryClient.arun`). A registry that fails leaves none:
        the answer may then name only the leases of the conversation."""
        get = getattr(self.tools, "visible_leases", None)
        if get is None:
            return None
        try:
            found = await maybe_await(get())
        except Exception as e:  # noqa: BLE001 - the answer is checked all the same
            trace.add("guardrail_error", error=f"{type(e).__name__}: {e}")
            return set()
        return None if found is None else set(found)

    async def check(
        self,
        call: ToolCall,
        result: ToolResult,
        tool_names: tuple[str, ...],
        step: int,
        trace: Trace,
    ) -> None:
        """Give a warning to a result in which, or in whose texts read, something
        looks like an instruction to the model. An error is the tool's own text. A
        whole lease takes tens of milliseconds, so the scan runs in a thread."""
        if result.is_error:
            return

        def find() -> list:
            found = scan(texts(result.content), tool_names)
            for read in result.read:
                found += scan(read, tool_names)
            return list(dict.fromkeys(found))  # a quote repeats the lease

        findings = await asyncio.to_thread(find)
        if not findings:
            return
        trace.add(
            "guardrail",
            where="tool",
            step=step,
            name=call.name,
            kinds=sorted({f.kind for f in findings}),
            found=[f.text for f in findings],
        )
        result.warning = warning(findings)

    def call_model(self, system, messages, tools, final_only, timeout, on_text, usage):
        if hasattr(self.model, "acall"):
            return self.model.acall(
                system, messages, tools, final_only, timeout, on_text, usage
            )
        return asyncio.to_thread(
            partial(self.model.call, system, messages, tools, final_only, timeout)
        )

    def limit(
        self,
        step: int,
        spent: float,
        estimate: float,
        deadline: float,
        tools: bool = False,
    ) -> StopReason | None:
        """The limit that ends the request before this step, if any. With `tools`, it is
        checked before a tool call, which leaves the next model call for the answer."""
        if deadline - self.clock() <= self.limits.reserve_s:
            return StopReason.TIMEOUT
        if spent + (1 if tools else 2) * estimate > self.limits.max_usd:
            return StopReason.BUDGET
        if not tools and step >= self.limits.max_steps:
            return StopReason.MAX_STEPS
        return None

    async def execute(
        self, call: ToolCall, deadline: float, step: int, trace: Trace, estimate: float
    ) -> ToolResult:
        """Run a tool call, repeating a transient failure of a retry-safe tool while the
        time and budget of the request allow; the result carries the cost of every
        attempt."""
        cost = 0.0
        for attempt in range(1, self.retries.max_attempts + 1):
            result = await self.attempt(
                call, deadline - self.clock() - self.limits.reserve_s, trace, step
            )
            cost += result.cost_usd
            result.cost_usd, result.attempts = cost, attempt
            if result.error_kind not in RETRYABLE or not self.tools.retry_safe(
                call.name
            ):
                return result
            if attempt == self.retries.max_attempts:
                break
            pause = (
                result.retry_after
                if result.retry_after is not None
                else min(
                    self.retries.backoff_s * 2 ** (attempt - 1),
                    self.retries.max_backoff_s,
                )
            )
            # A service that asks for a longer pause than allowed would refuse an
            # earlier retry too.
            if pause > self.retries.max_backoff_s:
                break
            no_time = deadline - self.clock() - pause <= self.limits.reserve_s
            no_money = trace.cost_usd + cost + estimate > self.limits.max_usd
            if no_time or no_money:
                break
            trace.add(
                "tool_retry",
                step=step,
                name=call.name,
                attempt=attempt,
                error=result.content,
                pause_s=pause,
            )
            await maybe_await(self.sleep(pause))
        result.content = UNAVAILABLE.format(
            name=call.name, error=result.content, attempts=result.attempts
        )
        return result

    async def attempt(
        self, call: ToolCall, timeout: float, trace: Trace, step: int
    ) -> ToolResult:
        own = self.tools.timeout_s(call.name) or self.limits.tool_timeout_s
        timeout = min(own, timeout)
        # The thread's own future, shielded from the waiting: when the wait ends
        # early, the thread still ends, and what it spent is charged then.
        thread = asyncio.get_running_loop().run_in_executor(
            None, self.tools.execute, call
        )
        late = partial(after_stop, trace, step, call)
        try:
            if self.tools.side_effect(call.name):
                # Without a time limit: a tool cut by a timeout would still act after
                # the model was told it had not; a cancelled request leaves it to end
                # on its own. The event loop stays free meanwhile.
                return await asyncio.shield(thread)
            return await within(asyncio.shield(thread), timeout)
        except TimeoutError:
            thread.add_done_callback(late)
            return ToolResult(
                f"Tool {call.name} timed out after {timeout:.0f} s.",
                True,
                error_kind="timeout",
            )
        except asyncio.CancelledError:
            thread.add_done_callback(late)
            raise
        except Exception as e:  # noqa: BLE001 - the model gets the error, the loop goes on
            return ToolResult(
                f"Tool {call.name} failed: {type(e).__name__}: {e}",
                True,
                error_kind="exception",
            )


def close_quietly(runner: asyncio.Runner) -> None:
    """Close the event loop of `run` when its agent is collected; collected while
    another loop runs in this thread (a test, a server), it is left to the process.

    The garbage collector calls this in whatever thread it runs in, even one that is
    still starting while another waits for it; closing the runner waits for the
    threads of its pool, so it is done in a thread of its own, and nothing here
    waits."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:  # no loop runs here: the runner's own may be closed
        threading.Thread(target=runner.close, daemon=True).start()


def after_stop(trace: Trace, step: int, call: ToolCall, thread: asyncio.Future) -> None:
    """A tool's thread ended after the request stopped waiting for it: charge what it
    spent, and record what it did (an action of a cancelled request still happened)."""
    if thread.cancelled():
        return
    error = thread.exception()
    result = None if error else thread.result()
    trace.charge(
        "tool_after_stop",
        getattr(error, "cost_usd", 0.0) if error else result.cost_usd,
        step=step,
        name=call.name,
        is_error=bool(error) or result.is_error,
        content=f"{type(error).__name__}: {error}" if error else result.content,
    )
