"""A local model for when Claude cannot answer: weaker, said so, never quietly.

The API's agent calls Claude through `FallbackModel`. A call Claude fails to answer
after the SDK's own repeats (429, 5xx, the SDK's time limit, a broken connection) goes
to a local model through Ollama (`OllamaModel`, qwen3:8b), and the reply says so
(`Reply.fallback`); the loop writes a `fallback` event and the answer is marked
degraded. An error of the request itself (400, 401, 403) is not Claude being down: it
is raised as before, so that it is seen and fixed, not hidden behind a weaker answer.

After `FAILURES` failures of Claude in a row the process stops asking it for
`COOLDOWN_S` seconds (`Breaker`): every call goes to the local model at once, instead
of waiting for one more failure. Then one call tries Claude again; if it answers, the
breaker closes.

The local model gets only the tools that read (`READ_ONLY`): search, the registry,
the notes. Not the tools with a side effect, nor `extract_red_flags` and
`draft_redline`, which call Claude themselves and would fail as it does: qwen3:8b,
measured on the extraction of stage 1, found the fields of a lease right 0.39 of the
time against 0.96 for Haiku. A tool call it makes outside them is dropped.

A call of Claude that failed after it began costs what the API counted, the input at
least; the reply carries it (`Reply.failed_usage`) and the loop charges it. The local
model gets what is left of the call's time, not the whole of it. A Claude that does
not answer at all spends most of that time on the SDK's own time limit and repeats,
so the fallback helps most when Claude fails fast: a refused connection, 5xx, 429.
The stream of `/ask/stream` may then show the start of Claude's text before the
local model's; the final answer (`done`) is the local model's alone.

Only the API's questions use it (`/ask`, `/ask/stream`); a full check in the worker
fails honestly and can be run again later, and the terminal and the evals stay on
Claude, which is what they measure.
"""

import itertools
import time
from collections.abc import Callable

import anthropic
import httpx

from lease_redflag_detector.agent.loop import Reply, ToolCall, maybe_await

READ_ONLY = frozenset(
    {"search_corpus", "find_leases", "get_lease", "read_lease_section", "recall_notes"}
)
FAILURES = 3
COOLDOWN_S = 60.0
CONTEXT_TOKENS = 16384  # the system prompt, the tools and a lease section fit


def outage(error: Exception) -> str | None:
    """Why Claude counts as down for this error, or None for an error of the request
    itself; the names are those of `api/metrics.py` (`MODEL_ERRORS`)."""
    if isinstance(error, anthropic.APITimeoutError):
        return "timeout"
    if isinstance(error, anthropic.APIConnectionError):
        return "connection"
    if isinstance(error, anthropic.RateLimitError):
        return "rate_limit"
    if isinstance(error, anthropic.APIStatusError) and error.status_code >= 500:
        return "server"
    return None


class Breaker:
    """Claude is skipped after `failures` failures in a row, for `cooldown_s`."""

    def __init__(
        self,
        failures: int = FAILURES,
        cooldown_s: float = COOLDOWN_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.failures = failures
        self.cooldown_s = cooldown_s
        self.clock = clock
        self.count = 0
        self.opened_at: float | None = None

    def open(self) -> bool:
        """Whether to skip Claude now; after the cooldown, one call may try it."""
        if self.opened_at is None:
            return False
        if self.clock() - self.opened_at >= self.cooldown_s:
            self.opened_at = None  # half open: the next result decides
            self.count = self.failures - 1
            return False
        return True

    def failed(self) -> None:
        self.count += 1
        if self.count >= self.failures:
            self.opened_at = self.clock()

    def answered(self) -> None:
        self.count, self.opened_at = 0, None


def ollama_tools(tools: list[dict]) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("input_schema", {"type": "object"}),
            },
        }
        for t in tools
    ]


def ollama_messages(system: str, messages: list[dict]) -> list[dict]:
    """A conversation in the form of the Anthropic API (text, `tool_use` and
    `tool_result` blocks) in the form of Ollama's chat: a conversation Claude began
    can go on with the local model."""
    out = [{"role": "system", "content": system}]
    names = {}  # tool_use id → tool name, for the results
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            out.append({"role": message["role"], "content": content})
            continue
        texts = [b["text"] for b in content if b.get("type") == "text"]
        if message["role"] == "assistant":
            calls = []
            for b in content:
                if b.get("type") == "tool_use":
                    names[b["id"]] = b["name"]
                    calls.append(
                        {"function": {"name": b["name"], "arguments": b["input"]}}
                    )
            entry = {"role": "assistant", "content": "\n".join(texts)}
            if calls:
                entry["tool_calls"] = calls
            out.append(entry)
            continue
        for b in content:
            if b.get("type") == "tool_result":
                result = b.get("content", "")
                if isinstance(result, list):
                    result = "\n".join(x.get("text", "") for x in result)
                out.append(
                    {
                        "role": "tool",
                        "tool_name": names.get(b["tool_use_id"], ""),
                        "content": result,
                    }
                )
        if texts:
            out.append({"role": "user", "content": "\n".join(texts)})
    return out


class OllamaModel:
    """A local model through Ollama's chat API, with tools, without thinking."""

    errors = (httpx.HTTPError,)

    def __init__(self, name: str, host: str, client: httpx.AsyncClient | None = None):
        self.name = name
        self.client = client or httpx.AsyncClient(base_url=host)
        self.ids = itertools.count(1)

    async def acall(
        self, system, messages, tools, final_only, timeout, on_text=None, usage=None
    ) -> Reply:
        body = {
            "model": self.name,
            "messages": ollama_messages(system, messages),
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_ctx": CONTEXT_TOKENS},
        }
        if tools and not final_only:
            body["tools"] = ollama_tools(tools)
        r = await self.client.post("/api/chat", json=body, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        message = data["message"]
        text = message.get("content", "")
        calls = [
            ToolCall(f"local-{next(self.ids)}", c["function"]["name"],
                     c["function"].get("arguments") or {})
            for c in message.get("tool_calls") or []
        ]  # fmt: skip
        if text and on_text:
            await maybe_await(on_text(text))
        if usage:
            usage.input_tokens = data.get("prompt_eval_count", 0)
            usage.output_tokens = data.get("eval_count", 0)
        content = [{"type": "text", "text": text}] if text else []
        content += [
            {"type": "tool_use", "id": c.id, "name": c.name, "input": c.args}
            for c in calls
        ]
        return Reply(
            text=text,
            tool_calls=calls,
            content=content,
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
            stop_reason=data.get("done_reason"),
            model=self.name,
        )


class FallbackModel:
    """Claude, and the local model when Claude cannot answer (see the module)."""

    def __init__(
        self,
        primary,
        local: OllamaModel,
        breaker: Breaker,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.primary = primary
        self.local = local
        self.breaker = breaker
        self.clock = clock
        self.name = primary.name
        self.errors = (*primary.errors, *local.errors)

    async def acall(
        self, system, messages, tools, final_only, timeout, on_text=None, usage=None
    ) -> Reply:
        start = self.clock()
        failed_usage = (0, 0, 0, 0)
        reason = "breaker" if self.breaker.open() else None
        if reason is None:
            try:
                reply = await self.primary.acall(
                    system, messages, tools, final_only, timeout, on_text, usage
                )
            except anthropic.APIError as e:
                reason = outage(e)
                if reason is None:
                    raise
                self.breaker.failed()
                if usage:  # what the API counted before it failed
                    failed_usage = (
                        usage.input_tokens,
                        usage.output_tokens,
                        usage.cache_write_tokens,
                        usage.cache_read_tokens,
                    )
                    usage.input_tokens = usage.output_tokens = 0
                    usage.cache_write_tokens = usage.cache_read_tokens = 0
            else:
                self.breaker.answered()
                return reply
        allowed = [t for t in tools if t["name"] in READ_ONLY]
        left = max(timeout - (self.clock() - start), 0.1)  # the loop's limit holds
        reply = await self.local.acall(
            system, messages, allowed, final_only, left, on_text, usage
        )
        kept = [c for c in reply.tool_calls if c.name in READ_ONLY]
        if len(kept) < len(reply.tool_calls):  # a tool it was not given
            ids = {c.id for c in kept}
            reply.tool_calls = kept
            reply.content = [
                b for b in reply.content
                if b.get("type") != "tool_use" or b["id"] in ids
            ]  # fmt: skip
        reply.fallback = reason
        reply.failed_usage = failed_usage
        return reply
