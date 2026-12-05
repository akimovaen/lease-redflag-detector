"""What keeps the API within its money and its load: a cache of answers, and a limit of
requests and of dollars per API key, all in Redis.

**The cache.** The key holds everything the answer depends on: the question
(normalized: case, spaces, apostrophes), the model, the agent's config and prompts,
the policy in force, the corpus, the user (access rights and notes are per user) and
the revision of the notes, which changes whenever one is kept or forgotten. An answer
is kept for `CACHE_TTL_S` and only if it can be given again as it is (`cacheable`):
- not an error, and not an answer cut by a limit of steps, money or time: another
  try may do better;
- no tool failed: it may work next time;
- the registry said which leases the user sees: without it the answer names only the
  leases of the question (`guardrail_error`), and the next try may name them all;
- Claude answered every step: an answer of the local model (`fallback`) is weaker,
  and the same question should get Claude's once it is back;
- no tool with a side effect was called and no action waits for the lawyer: a cached
  answer would say a request was made or waits, while nothing would be done.
Confirmations are never cached. Two equal questions at the same moment both go to the
model: nothing locks a key while its answer is being made. The lease registry (the
texts of the leases and who may read them) is not in the key: it is files of the
repository, which change only with the code, and the server restarts then; a registry
that changes while it runs would need its own revision in the key.

**The limits.** Requests per minute per key: a counter per key and minute, `INCR` and
`EXPIRE` in one transaction, so that a counter never stays without its expiry; over
the limit, 429 with the seconds to the next minute. The minutes are fixed, so at the
turn of a minute a key may make twice the limit within seconds; and the counter
may count a request that is then refused as invalid (422).

Dollars per key and day (UTC): before a request its budget (`request_max_usd`, the
agent's own limit) is reserved, in one atomic step; if the day would then go over
the budget, the reserve is taken back and the request refused (429, until midnight
UTC). Requests at the same moment therefore cannot overrun it together, but for one
thing: the agent may go over its own limit by one tool call and the final answer
(`agent/loop.py`), so requests running at the turn of the day's budget may pass it
by that, about half a cent each. After the
request, however it ended (a client that went away included), the reserve is
replaced by the real cost, and a tool that was still running then (its thread cannot
be stopped) adds its cost when it ends. A process that dies in between leaves the
reserve for the rest of the day, on the safe side. A cached answer costs nothing and is given even
when the day's budget is spent; it still counts as a request of the minute. Redis
keeps a hash of the key, never the key.

**Without Redis** the cache is skipped and every request that the limits guard gets
503: without them the budget could not be held. Confirmations and /health do not
need Redis.
"""

import datetime
import hashlib
import json
import logging
import time
import unicodedata
from collections.abc import Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError

log = logging.getLogger("uvicorn.error")

SIDE_EFFECTS = {"submit_for_review", "remember", "forget"}
APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'"})


class Refused(Exception):
    def __init__(
        self,
        status: int,
        detail: str,
        retry_after: int | None = None,
        reason: str = "redis",  # minute, budget or redis, for the metrics
    ):
        super().__init__(detail)
        self.status = status
        self.reason = reason
        self.detail = detail
        self.retry_after = retry_after


def key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()[:16]


def normalize(question: str) -> str:
    text = unicodedata.normalize("NFC", question).translate(APOSTROPHES)
    return " ".join(text.casefold().split())


def unavailable(error: Exception) -> Refused:
    log.warning("Redis unavailable for the limits: %s", error)
    return Refused(503, "The limits cannot be checked; try again later.", 30)


class Limits:
    def __init__(
        self,
        redis: Redis,
        per_minute: int,
        budget_usd: float,
        request_max_usd: float,
        clock: Callable[[], float] = time.time,
    ):
        self.redis = redis
        self.per_minute = per_minute
        self.budget_usd = budget_usd
        self.request_max_usd = request_max_usd
        self.clock = clock

    def day(self, now: float) -> str:
        return datetime.datetime.fromtimestamp(now, datetime.UTC).date().isoformat()

    async def admit(self, api_key: str) -> None:
        """Count a request of the key; `Refused` over the limit per minute, or when
        Redis cannot tell."""
        now = self.clock()
        counter = f"rl:{key_hash(api_key)}:{int(now // 60)}"
        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                count, _ = await pipe.incr(counter).expire(counter, 60).execute()
        except (RedisError, OSError) as e:
            raise unavailable(e) from None
        if count > self.per_minute:
            raise Refused(
                429,
                f"Over {self.per_minute} requests a minute for this key.",
                60 - int(now % 60),
                reason="minute",
            )

    async def reserve(self, api_key: str) -> str:
        """Reserve a request's budget on the key's day and return the day's
        counter, for `settle`; `Refused` if that would go over the budget. Asked only
        when the answer is not in the cache, which costs nothing."""
        return await self.reserve_for(key_hash(api_key))

    async def reserve_for(self, hashed_key: str) -> str:
        """`reserve` by the hash of the key: the worker has no key."""
        now = self.clock()
        spend = f"budget:{hashed_key}:{self.day(now)}"
        try:
            async with self.redis.pipeline(transaction=True) as pipe:
                total, _ = await (
                    pipe.incrbyfloat(spend, self.request_max_usd)
                    .expire(spend, 2 * 86400)
                    .execute()
                )
            over = float(total) > self.budget_usd + 1e-9
            if over:
                await self.redis.incrbyfloat(spend, -self.request_max_usd)
        except (RedisError, OSError) as e:
            raise unavailable(e) from None
        if over:
            midnight = datetime.datetime.fromtimestamp(now, datetime.UTC).replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + datetime.timedelta(days=1)
            raise Refused(
                429,
                f"The daily budget of ${self.budget_usd:.2f} for this key is spent.",
                int(midnight.timestamp() - now),
                reason="budget",
            )
        return spend

    async def spent_today(self) -> float:
        """The dollars counted today on all keys, for the metrics."""
        total = 0.0
        async for key in self.redis.scan_iter(
            match=f"budget:*:{self.day(self.clock())}"
        ):
            total += float(await self.redis.get(key) or 0)
        return total

    async def add(self, spend: str, cost_usd: float) -> None:
        """A cost that came after the request was settled: a tool still running when
        it was cancelled or timed out."""
        try:
            await self.redis.incrbyfloat(spend, cost_usd)
        except (RedisError, OSError) as e:
            log.warning("Redis unavailable, a late cost was not counted: %s", e)

    async def settle(self, spend: str, cost_usd: float) -> None:
        """Replace the reserve of a request by its real cost."""
        try:
            await self.redis.incrbyfloat(spend, cost_usd - self.request_max_usd)
        except (RedisError, OSError) as e:
            log.warning("Redis unavailable, the reserve stays for the day: %s", e)


class AnswerCache:
    def __init__(self, redis: Redis, ttl_s: int):
        self.redis = redis
        self.ttl_s = ttl_s

    @staticmethod
    def key(question: str, user: str, versions: dict) -> str:
        data = json.dumps(
            {"q": normalize(question), "user": user, **versions},
            ensure_ascii=False,
            sort_keys=True,
        )
        return "cache:" + hashlib.sha256(data.encode()).hexdigest()

    async def get(self, key: str) -> dict | None:
        try:
            value = await self.redis.get(key)
        except (RedisError, OSError) as e:
            log.warning("Redis unavailable, the cache is skipped: %s", e)
            return None
        return json.loads(value) if value else None

    async def put(self, key: str, answer: dict) -> None:
        try:
            await self.redis.set(
                key, json.dumps(answer, ensure_ascii=False), ex=self.ttl_s
            )
        except (RedisError, OSError) as e:
            log.warning("Redis unavailable, the answer is not cached: %s", e)


def cacheable(stop_reason: str, pending: list, events: list[dict]) -> bool:
    """Whether an answer may be given again as it is (see the module docstring)."""
    if stop_reason != "final" or pending:
        return False
    for e in events:
        if e["kind"] in {"model_timeout", "model_error", "guardrail_error", "fallback"}:
            return False
        if e["kind"] == "tool" and (e["is_error"] or e["name"] in SIDE_EFFECTS):
            return False
    return True
