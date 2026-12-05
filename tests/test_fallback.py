"""The local model when Claude cannot answer (agent/fallback.py): fakes, no Ollama."""

import asyncio
import json

import anthropic
import httpx
import pytest
from test_api import (  # noqa: F401 - the fixtures come from test_api
    LAWYER,
    FakeServices,
    arq_on_fakeredis,
    ask,
    client,
    close_clients,
    http,
    worker,
)

from lease_redflag_detector.agent.fallback import (
    READ_ONLY,
    Breaker,
    FallbackModel,
    OllamaModel,
    ollama_messages,
    outage,
)
from lease_redflag_detector.agent.loop import (
    DEGRADED,
    Agent,
    Limits,
    Reply,
    ToolCall,
)
from lease_redflag_detector.api.metrics import REGISTRY, TraceMetrics

REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def status_error(cls, code):
    return cls("x", response=httpx.Response(code, request=REQUEST), body=None)


TOOLS = [{"name": n} for n in ("search_corpus", "submit_for_review", "draft_redline")]


def text(t="Відповідь.") -> Reply:
    return Reply(t, [], [{"type": "text", "text": t}])


class Primary:
    name = "claude-haiku-5-5"
    errors = (anthropic.APIError,)

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def acall(self, *args, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else text("Claude.")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class Local:
    name = "qwen3:8b"
    errors = (httpx.HTTPError,)

    def __init__(self, reply=None):
        self.reply = reply
        self.tools = None

    async def acall(self, system, messages, tools, *args, **kwargs):
        self.tools = [t["name"] for t in tools]
        reply = self.reply or text("Локальна.")
        reply.model = self.name
        return reply


def call(model):
    return asyncio.run(model.acall("s", [], TOOLS, False, 30))


def test_claude_counts_as_down_for_an_outage_not_for_an_error_of_the_request():
    assert outage(anthropic.APITimeoutError(REQUEST)) == "timeout"
    assert outage(anthropic.APIConnectionError(request=REQUEST)) == "connection"
    assert outage(status_error(anthropic.RateLimitError, 429)) == "rate_limit"
    assert outage(status_error(anthropic.InternalServerError, 500)) == "server"
    assert outage(status_error(anthropic.APIStatusError, 529)) == "server"
    for cls, code in (
        (anthropic.BadRequestError, 400),
        (anthropic.AuthenticationError, 401),
        (anthropic.PermissionDeniedError, 403),
    ):
        assert outage(status_error(cls, code)) is None


def test_an_outage_goes_to_the_local_model_with_the_tools_that_only_read():
    local = Local()
    model = FallbackModel(
        Primary(status_error(anthropic.InternalServerError, 503)), local, Breaker()
    )
    reply = call(model)
    assert reply.fallback == "server" and reply.model == "qwen3:8b"
    assert local.tools == ["search_corpus"]  # no side effect, no stage 1 or 2
    assert READ_ONLY >= set(local.tools)


def test_an_error_of_the_request_is_raised_not_hidden():
    local = Local()
    model = FallbackModel(
        Primary(status_error(anthropic.AuthenticationError, 401)), local, Breaker()
    )
    with pytest.raises(anthropic.AuthenticationError):
        call(model)
    assert local.tools is None


def test_a_tool_the_local_model_was_not_given_is_dropped():
    asked = Reply(
        "",
        [ToolCall("l1", "submit_for_review", {}), ToolCall("l2", "search_corpus", {})],
        [
            {"type": "tool_use", "id": "l1", "name": "submit_for_review", "input": {}},
            {"type": "tool_use", "id": "l2", "name": "search_corpus", "input": {}},
        ],
    )
    model = FallbackModel(
        Primary(anthropic.APITimeoutError(REQUEST)), Local(asked), Breaker()
    )
    reply = call(model)
    assert [c.name for c in reply.tool_calls] == ["search_corpus"]
    assert [b["id"] for b in reply.content] == ["l2"]


def test_the_breaker_skips_claude_after_three_failures_for_a_minute():
    clock = [0.0]
    breaker = Breaker(clock=lambda: clock[0])
    down = status_error(anthropic.InternalServerError, 503)
    primary = Primary(down, down, down, down)
    model = FallbackModel(primary, Local(), breaker)
    assert [call(model).fallback for _ in range(4)] == ["server"] * 3 + ["breaker"]
    assert primary.calls == 3  # the fourth went to the local model at once
    clock[0] = 61.0  # the cooldown is over: one call tries Claude again
    assert call(model).fallback == "server" and primary.calls == 4
    assert call(model).fallback == "breaker"  # it failed: open again
    clock[0] = 200.0
    assert call(model).fallback is None and primary.calls == 5  # Claude is back
    assert not breaker.open() and breaker.count == 0


def test_a_conversation_claude_began_goes_on_in_ollamas_form():
    messages = [
        {"role": "user", "content": "Що в п. 4.1?"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Шукаю."},
                {"type": "tool_use", "id": "t1", "name": "search_corpus",
                 "input": {"query": "4.1"}},
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "{}"}],
        },
    ]  # fmt: skip
    assert ollama_messages("S", messages) == [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "Що в п. 4.1?"},
        {
            "role": "assistant",
            "content": "Шукаю.",
            "tool_calls": [
                {"function": {"name": "search_corpus", "arguments": {"query": "4.1"}}}
            ],
        },
        {"role": "tool", "tool_name": "search_corpus", "content": "{}"},
    ]


def test_ollama_is_asked_without_thinking_and_its_tool_calls_are_read():
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": "Шукаю.",
                    "tool_calls": [
                        {"function": {"name": "search_corpus",
                                      "arguments": {"query": "оренда"}}}
                    ],
                },
                "prompt_eval_count": 900,
                "eval_count": 40,
                "done_reason": "stop",
            },
        )  # fmt: skip

    local = OllamaModel(
        "qwen3:8b",
        "http://ollama",
        httpx.AsyncClient(
            base_url="http://ollama", transport=httpx.MockTransport(answer)
        ),
    )
    pieces = []
    reply = asyncio.run(
        local.acall(
            "S",
            [{"role": "user", "content": "?"}],
            [{"name": "search_corpus", "input_schema": {"type": "object"}}],
            False,
            30,
            pieces.append,
        )
    )
    [body] = sent
    assert body["think"] is False and body["stream"] is False
    assert body["tools"][0]["function"]["name"] == "search_corpus"
    assert reply.tool_calls[0].args == {"query": "оренда"}
    assert reply.content[1]["type"] == "tool_use" and pieces == ["Шукаю."]
    assert (reply.input_tokens, reply.model) == (900, "qwen3:8b")


class Tools:
    def schemas(self):
        return TOOLS

    def timeout_s(self, name):
        return None

    def retry_safe(self, name):
        return True

    def side_effect(self, name):
        return False

    def start_request(self):
        pass

    def execute(self, call):
        raise AssertionError("no tool")


def test_an_answer_of_the_local_model_says_so_and_costs_nothing():
    model = FallbackModel(
        Primary(anthropic.APIConnectionError(request=REQUEST)), Local(), Breaker()
    )
    answer = Agent(model, Tools(), "s", Limits(), "{reason}").run("?")
    assert answer.degraded and answer.text == DEGRADED + "Локальна."
    kinds = [e["kind"] for e in answer.trace.events]
    assert kinds == ["request", "fallback", "model", "stop"]
    assert answer.trace.events[2]["model"] == "qwen3:8b"  # the one that answered
    assert answer.cost_usd == 0  # the local model has no price
    assert answer.trace.events[-1]["degraded"] is True


def value(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


def test_a_fallback_counts_as_a_failed_call_of_claude_for_its_alert():
    labels = {"provider": "anthropic", "model": "claude-z", "outcome": "server"}
    before = (
        value("model_calls_total", **labels),
        value("fallbacks_total", reason="server"),
        value("fallbacks_total", reason="breaker"),
        value("degraded_answers_total"),
    )
    m = TraceMetrics()
    m.observe({"kind": "request", "model": "claude-z"})
    m.observe({"kind": "fallback", "reason": "server", "model": "qwen3:8b"})
    m.observe({"kind": "fallback", "reason": "breaker", "model": "qwen3:8b"})
    m.observe({"kind": "model", "model": "qwen3:8b", "latency_s": 9.0, "cost_usd": 0})
    m.observe({"kind": "stop", "reason": "final", "degraded": True})
    after = (
        value("model_calls_total", **labels),
        value("fallbacks_total", reason="server"),
        value("fallbacks_total", reason="breaker"),
        value("degraded_answers_total"),
    )
    # The local model's answer is the local model's, not an ok call of Claude; the
    # call the breaker skipped counts for Claude as skipped, so that its alert does
    # not fall quiet while Claude is asked only once a minute.
    assert [b - a for a, b in zip(before, after, strict=True)] == [1, 1, 1, 1]
    assert (
        value(
            "model_calls_total",
            provider="anthropic",
            model="claude-z",
            outcome="skipped",
        )
        == 1
    )
    assert (
        value("model_calls_total", provider="anthropic", model="claude-z", outcome="ok")
        == 0
    )
    assert (
        value("model_calls_total", provider="local", model="qwen3:8b", outcome="ok")
        >= 1
    )


def degraded(reply_text="Локальна.") -> Reply:
    reply = text(reply_text)
    reply.model, reply.fallback = "qwen3:8b", "server"
    return reply


def test_the_api_marks_a_degraded_answer_and_does_not_cache_it(tmp_path):
    services = FakeServices(tmp_path, degraded())
    api = client(services)
    first = ask(api, "Хто погоджує поступки?").json()
    second = ask(api, "Хто погоджує поступки?").json()
    assert first["degraded"] and first["answer"].startswith(DEGRADED)
    assert not second["cached"]  # Claude's answer should come once it is back


@pytest.mark.usefixtures("arq_on_fakeredis")
def test_only_the_apis_questions_may_fall_back_not_a_check(tmp_path, monkeypatch):
    asked = []
    original = FakeServices.agent

    def agent(self, user, confirm, fallback=False):
        asked.append(fallback)
        return original(self, user, confirm, fallback)

    monkeypatch.setattr(FakeServices, "agent", agent)
    services = FakeServices(tmp_path, text())

    async def go():
        async with http(services) as c:
            await c.post("/ask", json={"question": "?"}, headers=LAWYER)
            await c.post("/ask/stream", json={"question": "Ще?"}, headers=LAWYER)
            await c.post("/checks", json={"lease_id": "lease_55572"}, headers=LAWYER)
            await worker(services).main()

    asyncio.run(go())
    assert asked == [True, True, False]


def test_the_local_model_gets_the_time_left_and_a_failed_start_is_paid_for():
    clock = [0.0]

    class SlowThenDown(Primary):
        async def acall(
            self, system, messages, tools, final_only, timeout, on_text=None, usage=None
        ):
            clock[0] += 50.0  # the SDK's repeats took 50 s of the call's 60
            usage.input_tokens, usage.output_tokens = 10_000, 200  # it had begun
            raise status_error(anthropic.InternalServerError, 503)

    class Times(Local):
        async def acall(
            self, system, messages, tools, final_only, timeout, *args, **kwargs
        ):
            self.timeout = timeout
            return await super().acall(system, messages, tools)

    local = Times()
    model = FallbackModel(SlowThenDown(), local, Breaker(), clock=lambda: clock[0])

    agent = Agent(
        model,
        Tools(),
        "s",
        Limits(request_timeout_s=90, reserve_s=30),
        "{reason}",
        clock=lambda: clock[0],
    )
    answer = agent.run("?")
    assert local.timeout == pytest.approx(10.0)  # 60 s for the call, 50 spent
    [fallback] = [e for e in answer.trace.events if e["kind"] == "fallback"]
    assert (fallback["input_tokens"], fallback["output_tokens"]) == (10_000, 200)
    assert fallback["cost_usd"] > 0 and answer.cost_usd == pytest.approx(
        fallback["cost_usd"]
    )  # Claude's start, paid for; the local model costs nothing
