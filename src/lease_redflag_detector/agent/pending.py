"""Actions that wait for the lawyer's confirmation, when she answers later (the API).

A tool with a side effect asks the lawyer before it acts (`confirm.py`). In the
terminal she answers at once; through the API the request cannot wait, so the tool
keeps the action here, written out in full, and does nothing. The lawyer confirms it
with a request of her own (`POST /confirmations/{id}`), and the code does the action
as it was kept: no model and no text of a document takes part, and nobody but the
user it was kept for may decide it.

An action waits 48 hours (`EXPIRES_H`): later the lease or the policy may have
changed, so it expires and the lease is checked again.

Deciding is one transaction: a waiting action is marked `applying` before it is done,
so two answers at once do it once, and `approved` (or `failed`) only after. A process
that stops in between leaves it `applying`: done or not, it is never done twice, and
the lawyer sees that it needs a look. The submission itself is idempotent too (the key
of the queue). The rights are those of the user when the action was kept; they are
not checked again. Like the queue, the file is local SQLite, not committed.
"""

import datetime
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from lease_redflag_detector.agent.memory import ACTIVE, NoteStore
from lease_redflag_detector.agent.queue import ApprovalQueue

ROOT = Path(__file__).resolve().parents[3]
PENDING = ROOT / "data" / "agent" / "pending.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    id TEXT PRIMARY KEY,
    user TEXT NOT NULL,
    tool TEXT NOT NULL,
    question TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    result TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
"""
WAITING, APPLYING = "waiting", "applying"
APPROVED, DECLINED, FAILED, EXPIRED = "approved", "declined", "failed", "expired"
EXPIRES_H = 48


class NotFound(Exception):
    """No such action for this user."""


class Decided(Exception):
    """The action was decided already, or has expired."""

    def __init__(self, action_id: str, status: str):
        super().__init__(action_id)
        self.status = status


@dataclass
class Action:
    id: str
    user: str
    tool: str
    question: str
    action: dict
    status: str
    result: dict | None
    created_at: str
    decided_at: str | None

    def public(self) -> dict:
        """What the lawyer is shown: not the action as kept (its points in full)."""
        return {
            "id": self.id,
            "tool": self.tool,
            "question": self.question,
            "status": self.status,
            "result": self.result,
            "created_at": self.created_at,
        }


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def expired(created_at: str) -> bool:
    age = datetime.datetime.now() - datetime.datetime.fromisoformat(created_at)
    return age > datetime.timedelta(hours=EXPIRES_H)


class PendingActions:
    def __init__(self, path: Path = PENDING):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def row(row: sqlite3.Row) -> Action:
        return Action(
            row["id"],
            row["user"],
            row["tool"],
            row["question"],
            json.loads(row["action"]),
            row["status"],
            json.loads(row["result"]) if row["result"] else None,
            row["created_at"],
            row["decided_at"],
        )

    def add(self, user: str, question: str, action: dict) -> str:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            n = db.execute("SELECT COUNT(*) FROM actions").fetchone()[0] + 1
            action_id = f"P-{n:04d}"
            db.execute(
                "INSERT INTO actions (id, user, tool, question, action, status, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    action_id,
                    user,
                    action["tool"],
                    question,
                    json.dumps(action, ensure_ascii=False),
                    WAITING,
                    now(),
                ),
            )
            db.execute("COMMIT")
        return action_id

    def get(self, action_id: str, user: str) -> Action:
        """The action, if it was kept for `user`; another user's is not found."""
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM actions WHERE id = ? AND user = ?", (action_id, user)
            ).fetchone()
        if row is None:
            raise NotFound(action_id)
        return self.row(row)

    def waiting(self, user: str) -> list[Action]:
        """The actions that still wait for `user`, not expired."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM actions WHERE user = ? AND status = ? ORDER BY id",
                (user, WAITING),
            ).fetchall()
        return [self.row(r) for r in rows if not expired(r["created_at"])]

    def decide(
        self,
        action_id: str,
        user: str,
        approve: bool,
        queue: ApprovalQueue,
        notes: NoteStore,
    ) -> Action:
        """Decline, or do the action as it was kept. Marked decided first, in one
        transaction, so that it is done at most once."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM actions WHERE id = ? AND user = ?", (action_id, user)
            ).fetchone()
            if row is None:
                db.execute("ROLLBACK")
                raise NotFound(action_id)
            if row["status"] == WAITING and expired(row["created_at"]):
                db.execute(
                    "UPDATE actions SET status = ?, decided_at = ? WHERE id = ?",
                    (EXPIRED, now(), action_id),
                )
                db.execute("COMMIT")
                raise Decided(action_id, EXPIRED)
            if row["status"] != WAITING:
                db.execute("ROLLBACK")
                raise Decided(action_id, row["status"])
            status = APPLYING if approve else DECLINED
            db.execute(
                "UPDATE actions SET status = ?, decided_at = ? WHERE id = ?",
                (status, now(), action_id),
            )
            db.execute("COMMIT")
        result = None
        if approve:
            try:
                result = apply(json.loads(row["action"]), queue, notes)
                status = APPROVED
            except Exception as e:  # noqa: BLE001 - kept as the action's result
                status, result = FAILED, {"error": f"{type(e).__name__}: {e}"}
        with self.connect() as db:
            db.execute(
                "UPDATE actions SET status = ?, result = ? WHERE id = ?",
                (status, json.dumps(result, ensure_ascii=False), action_id),
            )
        return self.get(action_id, user)


def apply(action: dict, queue: ApprovalQueue, notes: NoteStore) -> dict:
    """Do an action as the tool kept it."""
    if action["tool"] == "submit_for_review":
        request, created = queue.create(
            action["lease_id"], action["key"], action["items"], action["user"]
        )
        return {"request_id": request.id, "created": created, "status": request.status}
    if action["tool"] == "remember":
        note, created = notes.add(
            action["text"],
            action["user"],
            action["entity"],
            action["version"],
            action["lease_id"],
            action["topic"],
        )
        return {"note_id": note.id, "created": created}
    if action["tool"] == "forget":
        note = notes.get(action["note_id"])
        if note is None or note.status != ACTIVE:
            return {"note_id": action["note_id"], "changed": False}
        notes.forget(note.id, action["user"])
        return {"note_id": note.id, "changed": True}
    raise ValueError(f"Unknown action {action['tool']}")
