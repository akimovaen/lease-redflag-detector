"""The worker of the API's background jobs: the full check of a lease (stage 4).

    make worker                              next to make api, on the same Redis

A check takes a minute or more, so `POST /checks` does not wait for it: the API puts
a job in a queue in Redis (arq) and answers 202 with its id at once; this process
takes the jobs from the queue and runs the agent, as `/ask` does, with the same
config, budget and rights of the user; `GET /jobs/{id}` reads the status and the
result from Redis. The question to the agent is made here from the lease id (the
pattern of the registry), so no text of the request reaches the model. With
`submit`, the agent also submits the lease for the committee's review: the action
waits for the lawyer (`POST /confirmations/{id}`), as in `/ask`.

**Money.** The API reserves the most a request may cost on the key's day before the
job is queued; the job replaces it by the real cost when it ends, however it ends.

**A restart.** The queue and the results are in Redis, so a restart of the API loses
nothing. A worker stopped by a signal (Ctrl+C, `docker stop`) takes no new job and
waits up to `STOP_WAIT_S` for the checks it runs (compose gives it that long before it
kills it); a check still running then is cancelled and put back in the queue. A
worker that dies leaves its jobs marked as running
until `JOB_TIMEOUT_S` + 10 s, and another worker takes them then. A job is tried at
most `MAX_TRIES` times; a job that takes longer than `JOB_TIMEOUT_S` fails without
another try. A job may therefore be done twice, and pay twice: each try reserves
its own part of the day's budget (a try that died leaves its reserve for the day),
and a check that submits may leave two actions waiting for the lawyer; the queue's
key keeps one request for the committee even if both are confirmed. Each try has its
own trace, `<job id>-<try>`. A result is kept `KEEP_RESULT_H` hours, as long as an
action waits for the lawyer; a job that no worker takes within `JOB_EXPIRES_H` hours
(`app.py`) is dropped from the queue, its reserve kept for its day. Redis itself must
keep its data on disk (appendonly) for the queue to outlive a restart of Redis.

arq keeps the jobs and their results pickled in Redis: Redis must not be open to
anyone but the API and the worker. A job holds the user and a hash of the API key,
never the key. The log keeps what a job was (its id, try and arguments), not its
answer: the answer is kept in the result and the trace already, and a log is read by
more people than the lawyer's own results.
"""

import asyncio
import logging

from arq import cron, run_worker
from arq.connections import RedisSettings
from arq.worker import func
from pydantic import ValidationError
from redis.exceptions import RedisError

from lease_redflag_detector.agent.loop import StopReason
from lease_redflag_detector.agent.users import UnknownUser
from lease_redflag_detector.api import logs, metrics, retention
from lease_redflag_detector.api.app import (
    CHECK,
    ExampleKey,
    Run,
    Services,
    get_settings,
    job_trace_id,
    late_costs,
    settle,
    start,
    stop,
)
from lease_redflag_detector.api.limits import Refused
from lease_redflag_detector.api.logs import TRACE_ID

log = logging.getLogger("lease_redflag_detector.api.worker")  # not __main__ under -m

JOB_TIMEOUT_S = 300  # the agent stops itself at 240 s
STOP_WAIT_S = 240  # as long as the agent may take (request_timeout_s)
MAX_TRIES = 2
KEEP_RESULT_H = 48
PUSH_EVERY_S = 30  # the snapshot of the metrics, while no check runs


def check_question(lease_id: str, submit: bool) -> str:
    if submit:
        return f"Перевір договір {lease_id} і передай його на погодження комітету."
    return f"Перевір договір {lease_id} на ризики для орендодавця."


def failed(detail: str, trace_id: str | None = None) -> dict:
    return {"status": "failed", "detail": detail, "trace_id": trace_id}


async def check_lease(ctx: dict, **job) -> dict:
    """A full check of a lease (`check`), counted by how it ended; the worker's
    metrics then go to Redis for the API (`api/metrics.py`). A try cut by the time
    limit or by a stopping worker counts as cancelled."""
    outcome = "cancelled"
    try:
        outcome, result = await check(ctx, **job)
        return result
    finally:
        metrics.CHECK_JOBS.labels(outcome).inc()
        if ctx.get("redis") is not None:
            await push_metrics(ctx["redis"])


async def push_metrics(redis) -> None:
    try:
        await metrics.push(redis)
    except (RedisError, OSError) as e:  # TimeoutError (`PUSH_TIMEOUT_S`) is an OSError
        log.warning("Redis unavailable, the metrics are not pushed: %r", e)


async def check(
    ctx: dict, *, user: str, key: str, lease_id: str, submit: bool, spend: str
) -> tuple[str, dict]:
    """A full check of a lease for `user`: how it ended, and what `/ask` would
    return or why it failed; a cancelled job (the worker stops) is put back in the
    queue by arq."""
    services: Services = ctx["services"]
    trace_id = job_trace_id(ctx["job_id"], ctx["job_try"])
    # Every log line of this try carries it; arq runs each job in a task of its own,
    # so it stays there.
    TRACE_ID.set(trace_id)
    log.info("check started", extra={"lease_id": lease_id, "try": ctx["job_try"]})
    if ctx["job_try"] > 1:
        try:  # the reserve of the first try was settled or stays for the day
            spend = await services.limits.reserve_for(key)
        except Refused as e:
            return "budget", failed(e.detail)
    run = None
    try:
        run = await asyncio.to_thread(
            Run,
            services,
            user,
            late=late_costs(services, spend),
            trace_id=trace_id,
        )
        answer = await run.agent.arun(check_question(lease_id, submit), run.trace)
    except Exception:
        log.exception("The check of %s failed", lease_id)
        return "error", failed("Internal error.", run.trace_id if run else None)
    finally:
        await settle(services, spend, run)
    if answer.stop_reason == StopReason.MODEL_ERROR:
        return "model_unavailable", failed(
            "The model is unavailable; start the check again later.", run.trace_id
        )
    return "complete", {
        "status": "complete",
        "result": run.response(answer).model_dump(mode="json"),
    }


async def startup(ctx: dict) -> None:
    ctx["settings"] = get_settings()
    ctx["services"] = await start(ctx["settings"])
    ctx["pusher"] = asyncio.create_task(keep_pushing(ctx["redis"]))


async def keep_pushing(redis) -> None:
    """The snapshot of the metrics every 30 s, so that it stays live (its key
    expires in five minutes) while no check runs."""
    while True:
        await push_metrics(redis)
        await asyncio.sleep(PUSH_EVERY_S)


async def clean_traces(ctx: dict) -> None:
    """The traces older than `TRACE_KEEP_DAYS`, every hour (`api/retention.py`)."""
    await asyncio.to_thread(
        retention.clean, ctx["services"].traces, ctx["settings"].trace_keep_days
    )


async def shutdown(ctx: dict) -> None:
    if pusher := ctx.get("pusher"):
        pusher.cancel()
    await stop(ctx["services"])


class WorkerSettings:
    functions = (func(check_lease, name=CHECK),)
    cron_jobs = (cron(clean_traces, minute=0, run_at_startup=True),)
    on_startup = startup
    on_shutdown = shutdown
    job_timeout = JOB_TIMEOUT_S
    max_tries = MAX_TRIES
    keep_result = KEEP_RESULT_H * 3600
    job_completion_wait = STOP_WAIT_S
    # The answer is in the result and the trace; the log keeps metadata only.
    log_results = False


def main() -> None:  # pragma: no cover - started by make worker
    logs.setup()
    try:
        settings = get_settings()
    except (UnknownUser, ExampleKey) as e:
        raise SystemExit(f"API_KEYS: {e}") from None
    except ValidationError as e:  # TRACE_KEEP_DAYS under two days, a bad number
        raise SystemExit(f"Settings: {e}") from None
    run_worker(
        WorkerSettings, redis_settings=RedisSettings.from_dsn(settings.redis_url)
    )


if __name__ == "__main__":
    main()
