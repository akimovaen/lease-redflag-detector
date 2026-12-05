"""The trace of one agent request: every model call and tool call, as JSON lines.

Each event is written as soon as it happens, so a request that crashes or is killed
still leaves the steps it made. The evals read the trace to check which tools the
agent called, whether it acted without permission, its steps, cost and stop reason.
Every event holds the request's trace id when it has one (the API's, a job's). The
model calls a tool makes itself (stages 1 and 2) follow it as `tool_model` events:
time, tokens, attempts, and for a redline the search apart from the model; their cost
is part of the tool's.

Every text of an event is masked (`guardrails/pii.py`) before it is kept, written or
streamed: the question is masked before the model gets it, and this catches what
comes back in the model's text, the tools' arguments and results. An event in which
something was masked says which kinds and how many (`pii`).
"""

import json
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from lease_redflag_detector.extraction.metrics import cost_of
from lease_redflag_detector.guardrails.pii import mask


def masked(value, found: Counter[str]):
    """`value` with every string in it masked, at any depth; `found` counts."""
    if isinstance(value, str):
        text, kinds = mask(value)
        found.update(kinds)
        return text
    if isinstance(value, dict):
        return {k: masked(v, found) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [masked(v, found) for v in value]
    return value


class Trace:
    def __init__(
        self,
        path: Path | None = None,
        append: bool = False,
        question: int | None = None,
        listener: Callable[[dict], None] | None = None,
        trace_id: str | None = None,
    ) -> None:
        """`append`: add to the file, as the next question of a conversation does;
        `question`: its number, written into every event; `listener`: gets every
        event as it is added (the stream of the API); `trace_id`: the request's
        (`api/logs.py`), written into every event, so that an event still says
        whose it is when it is read apart from its file."""
        self.path = path
        self.listener = listener
        self.question = question
        self.trace_id = trace_id
        self.events: list[dict] = []
        self.cost_usd = 0.0
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            if not append:
                path.write_text("")

    def add(self, kind: str, **fields) -> dict:
        found: Counter[str] = Counter()
        fields = masked(fields, found)
        if found:  # added to what the caller masked itself, if it says so
            fields["pii"] = dict(Counter(fields.get("pii") or {}) + found)
        event = {"kind": kind, "time": round(time.time(), 3), **fields}
        if self.trace_id is not None:
            event["trace_id"] = self.trace_id
        if self.question is not None:
            event["question"] = self.question
        self.events.append(event)
        if self.path:
            with self.path.open("a") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")
        if self.listener:
            self.listener(event)
        return event

    def model_call(
        self, step: int, model: str, reply, latency_s: float, final_only: bool
    ):
        # A model without a price (a fake, a local model) costs nothing.
        cost = cost_of(model, reply) or 0.0
        self.cost_usd += cost
        return self.add(
            "model",
            step=step,
            model=model,  # the one that answered: the local one in a fallback
            final_only=final_only,
            text=reply.text,
            tool_calls=[{"name": c.name, "args": c.args} for c in reply.tool_calls],
            stop_reason=reply.stop_reason,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cache_write_tokens=getattr(reply, "cache_write_tokens", 0),
            cache_read_tokens=getattr(reply, "cache_read_tokens", 0),
            cost_usd=round(cost, 6),
            latency_s=round(latency_s, 3),
        )

    def tool_call(self, step: int, call, result, latency_s: float):
        self.cost_usd += result.cost_usd
        return self.add(
            "tool",
            step=step,
            name=call.name,
            args=call.args,
            content=result.content,
            is_error=result.is_error,
            error_kind=result.error_kind,
            attempts=result.attempts,
            cost_usd=round(result.cost_usd, 6),
            latency_s=round(latency_s, 3),
        )

    def charge(self, kind: str, cost_usd: float, **fields) -> dict:
        """A model call made outside the loop, e.g. a summary of the conversation:
        its cost counts toward the budget of the request."""
        self.cost_usd += cost_usd
        return self.add(kind, cost_usd=round(cost_usd, 6), **fields)

    def tool_calls(self) -> list[dict]:
        return [e for e in self.events if e["kind"] == "tool"]
