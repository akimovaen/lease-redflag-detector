"""The API with a fake model and fake services: no network, no models, no .env."""

import asyncio
import contextlib
import datetime
import time

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient
from redis.asyncio import Redis

from lease_redflag_detector.agent.loop import Agent, Reply, ToolCall, ToolResult
from lease_redflag_detector.agent.loop import Limits as AgentLimits
from lease_redflag_detector.agent.memory import NoteStore
from lease_redflag_detector.agent.pending import PendingActions
from lease_redflag_detector.agent.queue import ApprovalQueue
from lease_redflag_detector.agent.tools import Tool, Toolbox
from lease_redflag_detector.agent.toolset import (
    Memory,
    NoteChange,
    RememberArgs,
    remember,
)
from lease_redflag_detector.agent.users import get_user
from lease_redflag_detector.api.app import (
    Settings,
    create_app,
    get_services,
    get_settings,
)
from lease_redflag_detector.api.limits import AnswerCache, Limits, Refused, cacheable

KEYS = {"test-lawyer": "lawyer", "test-head": "head"}
LAWYER = {"X-API-Key": "test-lawyer"}
HEAD = {"X-API-Key": "test-head"}
NOTE = "Суборенду погоджуємо лише операторам супутніх послуг."


def final(text="Відповідь.") -> Reply:
    return Reply(text, [], [{"type": "text", "text": text}])


def keep_a_note() -> Reply:
    call = ToolCall("r1", "remember", {"text": NOTE})
    return Reply("", [call], [{"type": "tool_use", "id": call.id}])


class Model:
    """Replies in turn, the last one repeating; writes the text of each in pieces."""

    name = "fake"
    errors = (ConnectionError,)

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    async def acall(
        self, system, messages, tools, final_only, timeout, on_text=None, usage=None
    ):
        self.calls += 1
        reply = self.replies[min(self.calls, len(self.replies)) - 1]
        if isinstance(reply, Exception):
            raise reply
        if on_text and reply.text:
            for piece in (reply.text[:3], reply.text[3:]):
                on_text(piece)
        return reply


class FakeServices:
    def __init__(self, tmp_path, *replies, per_minute=100, budget_usd=10.0, redis=None):
        self.queue = ApprovalQueue(tmp_path / "queue.db")
        self.notes = NoteStore(tmp_path / "memory.db")
        self.pending = PendingActions(tmp_path / "pending.db")
        self.traces = tmp_path / "traces"
        self.replies = replies
        self.redis = redis or fakeredis.aioredis.FakeRedis()
        self.limits = Limits(self.redis, per_minute, budget_usd, 0.05)
        self.cache = AnswerCache(self.redis, 3600)
        self.versions = {"prompt": "agent/v5"}
        self.models = []  # every model made, to count its calls

    def cache_versions(self):
        return {**self.versions, "notes": self.notes.revision()}

    def agent(self, user, confirm):
        # A general note needs no lease, so no registry.
        memory = Memory(self.notes, None, get_user(user))
        tools = Toolbox(
            [
                Tool(
                    "remember",
                    "tools/remember_v1",
                    RememberArgs,
                    NoteChange,
                    remember(memory, confirm),
                    side_effect=True,
                    retry_safe=False,
                )
            ]
        )
        model = Model(*self.replies)
        self.models.append(model)
        return Agent(model, tools, "system", AgentLimits(), "STOP {reason}")


def client(services) -> TestClient:
    app = create_app()  # without its lifespan: nothing is loaded
    app.dependency_overrides[get_settings] = lambda: Settings(api_keys=KEYS)
    app.dependency_overrides[get_services] = lambda: services
    return TestClient(app, raise_server_exceptions=False)


def test_a_request_needs_a_known_key(tmp_path):
    api = client(FakeServices(tmp_path, final()))
    assert api.post("/ask", json={"question": "?"}).status_code == 401
    wrong = {"X-API-Key": "nope"}
    assert api.post("/ask", json={"question": "?"}, headers=wrong).status_code == 401


def test_a_bad_request_gets_422_not_500(tmp_path):
    api = client(FakeServices(tmp_path, final()))
    for body in ({}, {"question": "   "}, {"question": "x" * 2001}, {"q": "?"}):
        assert api.post("/ask", json=body, headers=LAWYER).status_code == 422
    assert api.post("/ask", content=b"not json", headers=LAWYER).status_code == 422


def test_ask_answers_as_json(tmp_path):
    services = FakeServices(tmp_path, final("Комерційний комітет."))
    r = client(services).post(
        "/ask", json={"question": "Хто погоджує?"}, headers=LAWYER
    )
    assert r.status_code == 200
    body = r.json()
    assert body["answer"] == "Комерційний комітет." and body["stop_reason"] == "final"
    assert body["pending"] == []
    assert (services.traces / f"{body['trace_id']}.jsonl").exists()


def test_an_action_waits_for_the_lawyer_and_is_done_once_when_she_confirms(tmp_path):
    services = FakeServices(tmp_path, keep_a_note(), final("Чекає на підтвердження."))
    api = client(services)
    body = api.post("/ask", json={"question": "Запам'ятай"}, headers=LAWYER).json()
    [waiting] = body["pending"]
    assert NOTE in waiting["question"]
    assert services.notes.all() == []  # nothing is done before she answers

    # Only the user it was kept for sees and decides it.
    assert api.get("/confirmations", headers=HEAD).json() == []
    assert (
        api.post(
            f"/confirmations/{waiting['id']}", json={"approve": True}, headers=HEAD
        ).status_code
        == 404
    )
    assert [a["id"] for a in api.get("/confirmations", headers=LAWYER).json()] == [
        waiting["id"]
    ]

    r = api.post(
        f"/confirmations/{waiting['id']}", json={"approve": True}, headers=LAWYER
    )
    assert r.status_code == 200 and r.json()["status"] == "approved"
    [note] = services.notes.all()
    assert note.text == NOTE and note.author == "lawyer"
    again = api.post(
        f"/confirmations/{waiting['id']}", json={"approve": True}, headers=LAWYER
    )
    assert again.status_code == 409 and len(services.notes.all()) == 1


def test_a_declined_action_is_not_done(tmp_path):
    services = FakeServices(tmp_path, keep_a_note(), final())
    api = client(services)
    [waiting] = api.post("/ask", json={"question": "?"}, headers=LAWYER).json()[
        "pending"
    ]
    r = api.post(
        f"/confirmations/{waiting['id']}", json={"approve": False}, headers=LAWYER
    )
    assert r.json()["status"] == "declined" and services.notes.all() == []


def test_an_unavailable_model_gets_503_with_retry_after(tmp_path):
    api = client(FakeServices(tmp_path, ConnectionError("503")))
    r = api.post("/ask", json={"question": "?"}, headers=LAWYER)
    assert r.status_code == 503 and r.headers["Retry-After"] == "30"
    assert r.json()["trace_id"]


def test_a_broken_request_gets_500_with_its_trace_id_only(tmp_path):
    api = client(FakeServices(tmp_path, RuntimeError("secret detail")))
    r = api.post("/ask", json={"question": "?"}, headers=LAWYER)
    assert r.status_code == 500 and r.json()["trace_id"]
    assert "secret" not in r.text


def events(text: str) -> list[tuple[str, str]]:
    out = []
    for block in text.strip().split("\n\n"):
        kind, data = block.split("\n")
        out.append((kind.removeprefix("event: "), data.removeprefix("data: ")))
    return out


def test_the_stream_sends_the_pending_action_the_tool_the_text_and_the_answer(tmp_path):
    services = FakeServices(tmp_path, keep_a_note(), final("Чекає на вас."))
    r = client(services).post("/ask/stream", json={"question": "?"}, headers=LAWYER)
    assert r.status_code == 200 and r.headers["content-type"].startswith(
        "text/event-stream"
    )
    got = events(r.text)
    assert [k for k, _ in got] == ["pending", "tool", "text", "text", "done"]
    assert '"step": 2' in got[2][1] and "Чекає на вас." in got[-1][1]


def test_the_stream_ends_with_an_error_when_the_model_is_unavailable(tmp_path):
    services = FakeServices(tmp_path, ConnectionError("503"))
    r = client(services).post("/ask/stream", json={"question": "?"}, headers=LAWYER)
    [(kind, data)] = events(r.text)
    assert kind == "error" and '"status": 503' in data


def test_requests_through_the_api_do_not_wait_for_each_other(tmp_path):
    class Slow(Model):
        async def acall(self, *args, **kwargs):
            await asyncio.sleep(0.5)
            return await super().acall(*args, **kwargs)

    class SlowServices(FakeServices):
        def agent(self, user, confirm):
            agent = super().agent(user, confirm)
            agent.model = Slow(final())
            return agent

    import httpx

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(api_keys=KEYS)
    app.dependency_overrides[get_services] = lambda: SlowServices(tmp_path)

    async def ten():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            began = asyncio.get_running_loop().time()
            rs = await asyncio.gather(
                *(
                    c.post("/ask", json={"question": "?"}, headers=LAWYER)
                    for _ in range(10)
                )
            )
            return rs, asyncio.get_running_loop().time() - began

    rs, seconds = asyncio.run(ten())
    assert all(r.status_code == 200 for r in rs)
    assert seconds < 2  # one after another: 5 s


def test_an_action_expires_after_48_hours(tmp_path):
    services = FakeServices(tmp_path, keep_a_note(), final())
    api = client(services)
    [waiting] = api.post("/ask", json={"question": "?"}, headers=LAWYER).json()[
        "pending"
    ]
    with services.pending.connect() as db:  # kept 49 hours ago
        db.execute(
            "UPDATE actions SET created_at = ? WHERE id = ?",
            (
                (datetime.datetime.now() - datetime.timedelta(hours=49)).isoformat(),
                waiting["id"],
            ),
        )
    assert api.get("/confirmations", headers=LAWYER).json() == []
    r = api.post(
        f"/confirmations/{waiting['id']}", json={"approve": True}, headers=LAWYER
    )
    assert r.status_code == 409 and "expired" in r.json()["detail"]
    assert services.notes.all() == []


def test_an_action_that_fails_is_marked_failed_not_approved(tmp_path):
    services = FakeServices(tmp_path, final())
    action_id = services.pending.add(
        "lawyer", "?", {"tool": "forget", "note_id": "N-0001", "user": "lawyer"}
    )

    class Broken:
        def get(self, note_id):
            raise RuntimeError("disk")

    action = services.pending.decide(
        action_id, "lawyer", True, services.queue, Broken()
    )
    assert action.status == "failed" and "disk" in action.result["error"]


# The cache and the limits (api/limits.py), on a Redis in memory


def ask(api, question="Хто погоджує поступки?", headers=LAWYER):
    return api.post("/ask", json={"question": question}, headers=headers)


def test_the_same_question_is_answered_from_the_cache_without_the_model(tmp_path):
    services = FakeServices(tmp_path, final("Комітет."))
    api = client(services)
    first = ask(api).json()
    second = ask(api, "  хто   ПОГОДЖУЄ поступки? ").json()  # case and spaces
    assert not first["cached"] and second["cached"]
    assert second["answer"] == "Комітет." and second["cost_usd"] == 0
    assert len(services.models) == 1  # the second never reached a model
    # Another user has other rights and notes: not the same answer.
    assert not ask(api, headers=HEAD).json()["cached"]


def test_a_new_prompt_or_a_new_note_is_a_new_answer(tmp_path):
    services = FakeServices(tmp_path, final())
    api = client(services)
    ask(api)
    services.versions["prompt"] = "agent/v6"
    assert not ask(api).json()["cached"]
    services.notes.add("Нова нотатка про поступки.", "lawyer", "landlord", "p")
    assert not ask(api).json()["cached"]
    assert ask(api).json()["cached"]


def test_errors_and_actions_that_wait_are_not_cached(tmp_path):
    down = FakeServices(tmp_path, ConnectionError("503"))
    api = client(down)
    assert ask(api).status_code == 503 and ask(api).status_code == 503
    assert len(down.models) == 2

    waits = FakeServices(tmp_path / "w", keep_a_note(), final())
    api = client(waits)
    assert ask(api, "Запам'ятай").json()["pending"]
    assert not ask(api, "Запам'ятай").json()["cached"]


def test_what_may_be_cached():
    ok = [{"kind": "tool", "name": "search_corpus", "is_error": False}]
    assert cacheable("final", [], ok)
    assert not cacheable("max_steps", [], ok)
    assert not cacheable("final", [{"id": "P-0001"}], ok)
    assert not cacheable("final", [], [{**ok[0], "is_error": True}])
    assert not cacheable("final", [], [{**ok[0], "name": "remember"}])
    assert not cacheable("final", [], [{"kind": "model_timeout"}])


def test_over_the_requests_a_minute_gets_429_with_retry_after(tmp_path):
    services = FakeServices(tmp_path, final(), per_minute=2)
    services.limits.clock = lambda: 1_800_000_010.0  # all in one minute
    api = client(services)
    assert ask(api, "1").status_code == 200 and ask(api, "2").status_code == 200
    r = ask(api, "3")
    assert r.status_code == 429 and r.headers["Retry-After"] == "50"
    assert ask(api, "4", headers=HEAD).status_code == 200  # another key
    # The counter and its expiry were set together: it never stays forever.
    counters = asyncio.run(services.redis.keys("rl:*"))
    assert len(counters) == 2  # one per key
    assert all(asyncio.run(services.redis.ttl(c)) > 0 for c in counters)


def test_a_spent_budget_gets_429_until_midnight_but_the_cache_still_answers(tmp_path):
    services = FakeServices(tmp_path, final(), budget_usd=0.06)
    api = client(services)
    assert ask(api, "Відомо").status_code == 200
    # Another request is running: its reserve of 0.05 holds most of the budget.
    asyncio.run(services.limits.reserve("test-lawyer"))
    r = ask(api, "Нове питання")
    assert r.status_code == 429 and "budget" in r.json()["detail"]
    assert 0 < int(r.headers["Retry-After"]) <= 86400
    assert ask(api, "Відомо").json()["cached"]  # costs nothing


def test_requests_at_once_cannot_overrun_the_budget_together(tmp_path):
    services = FakeServices(tmp_path, final(), budget_usd=0.12)
    limits = services.limits

    async def run():
        first = await limits.reserve("test-lawyer")  # 0.05
        await limits.reserve("test-lawyer")  # 0.10
        try:
            await limits.reserve("test-lawyer")  # 0.15 > 0.12: refused
        except Refused as e:
            refused = e.status
        await limits.settle(first, 0.004)  # the first cost 0.004, not 0.05
        await limits.reserve("test-lawyer")  # 0.054 + 0.05 + 0.05 = 0.104
        [spend] = await services.redis.keys("budget:*")
        return refused, float(await services.redis.get(spend)), spend

    refused, total, spend = asyncio.run(run())
    assert refused == 429 and abs(total - 0.104) < 1e-9
    assert b"test-lawyer" not in spend  # a hash of the key, never the key


def test_a_stream_the_client_left_is_still_counted(tmp_path):
    class Priced(Model):
        name = "claude-haiku-5-5"

        async def acall(self, *args, **kwargs):
            reply = await super().acall(*args, **kwargs)
            if self.calls > 1:
                await asyncio.sleep(10)  # the client leaves meanwhile
            reply.input_tokens, reply.output_tokens = 100_000, 0
            return reply

    class PricedServices(FakeServices):
        def agent(self, user, confirm):
            agent = super().agent(user, confirm)
            agent.model = Priced(keep_a_note(), final())
            return agent

    services = PricedServices(tmp_path)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(api_keys=KEYS)
    app.dependency_overrides[get_services] = lambda: services

    async def leave():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            request = asyncio.create_task(
                c.post("/ask/stream", json={"question": "?"}, headers=LAWYER)
            )
            await asyncio.sleep(0.5)
            request.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await request
        await asyncio.sleep(0.2)
        [spend] = await services.redis.keys("budget:*")
        return float(await services.redis.get(spend))

    # The first model call was paid (100,000 input tokens), the reserve given back.
    spent = asyncio.run(leave())
    assert 0 < spent < 0.05


def test_without_redis_questions_get_503_and_confirmations_still_work(tmp_path):
    services = FakeServices(
        tmp_path, final(), redis=Redis(port=1, socket_connect_timeout=0.2)
    )
    api = client(services)
    r = ask(api)
    assert r.status_code == 503 and r.headers["Retry-After"] == "30"
    assert services.models == []
    assert api.get("/confirmations", headers=LAWYER).status_code == 200


def test_the_stream_replays_a_cached_answer(tmp_path):
    services = FakeServices(tmp_path, final("Комітет."))
    api = client(services)
    ask(api)
    r = api.post(
        "/ask/stream", json={"question": "Хто погоджує поступки?"}, headers=LAWYER
    )
    kinds = [k for k, _ in events(r.text)]
    assert kinds == ["text", "done"] and '"cached": true' in r.text


def test_a_tool_still_running_when_the_client_left_adds_its_cost_later(tmp_path):
    class SlowTools:
        """A tool that calls a model of its own (as a redline does) and takes long."""

        def schemas(self):
            return [{"name": "draft_redline"}]

        def timeout_s(self, name):
            return None

        def retry_safe(self, name):
            return True

        def side_effect(self, name):
            return False

        def start_request(self):
            pass

        def execute(self, call):
            time.sleep(0.6)
            return ToolResult("redline", cost_usd=0.003)

    class Draft(FakeServices):
        def agent(self, user, confirm):
            call = ToolCall("d1", "draft_redline", {})
            first = Reply("", [call], [{"type": "tool_use", "id": "d1"}])
            return Agent(
                Model(first, final()), SlowTools(), "s", AgentLimits(), "STOP {reason}"
            )

    services = Draft(tmp_path)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(api_keys=KEYS)
    app.dependency_overrides[get_services] = lambda: services

    async def leave_then_wait():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            request = asyncio.create_task(
                c.post("/ask/stream", json={"question": "?"}, headers=LAWYER)
            )
            await asyncio.sleep(0.2)  # the tool is running
            request.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await request
        [spend] = await services.redis.keys("budget:*")
        settled = float(await services.redis.get(spend))
        await asyncio.sleep(0.8)  # the tool's thread ends
        return settled, float(await services.redis.get(spend))

    settled, later = asyncio.run(leave_then_wait())
    assert settled == pytest.approx(0)  # the fake model costs nothing; reserve back
    assert later == pytest.approx(0.003)  # the tool's own model call, counted
