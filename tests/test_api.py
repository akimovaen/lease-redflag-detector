"""The API with a fake model and fake services: no network, no models, no .env."""

import asyncio
import datetime

from fastapi.testclient import TestClient

from lease_redflag_detector.agent.loop import Agent, Limits, Reply, ToolCall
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
    def __init__(self, tmp_path, *replies):
        self.queue = ApprovalQueue(tmp_path / "queue.db")
        self.notes = NoteStore(tmp_path / "memory.db")
        self.pending = PendingActions(tmp_path / "pending.db")
        self.traces = tmp_path / "traces"
        self.replies = replies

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
        return Agent(Model(*self.replies), tools, "system", Limits(), "STOP {reason}")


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
