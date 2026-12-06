"""One trace id per request, and logs as JSON lines that carry it.

Every HTTP request gets a trace id when it comes in (`TraceIds`): the response carries
it in `X-Trace-Id`, whatever its status (401 and 429 too), the agent's trace file is
named by it and every event of the trace holds it, and every log line written while
the request runs has it. A background check has its own, `<job id>-<try>`, set by the
worker. The server makes the id: one sent by a client is not taken, so that nobody can
put another request's id into the logs.

The logs are JSON, one object a line: the time, the level, the logger, the message,
the trace id when there is one, and the fields a line was given (`extra`). They hold
what happened, never what was asked or answered: the question and the answer are in
the trace, which fewer people read. The text of a line and of an exception is masked
all the same (`guardrails/pii.py`), since an error may quote what it failed on. The
API writes one line per request (`request`): its method and path, status, user and
seconds; not for a `/health`, `/metrics` or `/stats` that answered, which compose,
Prometheus and the demo page ask every few seconds and would drown the lawyers' requests. A request that breaks is answered here, with its id, and logged with it.

arq's own lines on a job (taken, done) are written outside the job and have no trace
id; they name the job, and the worker's `check started` line ties the job to its id.
"""

import contextvars
import json
import logging
import logging.config
import time
import uuid
from collections.abc import Callable

from lease_redflag_detector.api import metrics
from lease_redflag_detector.guardrails.pii import mask

TRACE_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "trace_id", default=None
)
HEADER = b"x-trace-id"
# no `request` line when they answer 200: asked every few seconds (the demo page
# reads /stats every five)
QUIET = {"/health", "/metrics", "/stats"}

log = logging.getLogger("lease_redflag_detector.api")

# The attributes every LogRecord has; the others came with `extra`.
STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", None, None))) | {
    "message",
    "asctime",
    "taskName",
    "color_message",  # uvicorn's own copy of the message
}


def new_trace_id() -> str:
    return uuid.uuid4().hex


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line = {
            "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S")
            + f".{int(record.msecs):03d}",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if trace_id := TRACE_ID.get():
            line["trace_id"] = trace_id
        line |= {k: v for k, v in vars(record).items() if k not in STANDARD}
        if record.exc_info:
            line["exception"] = self.formatException(record.exc_info)
        line = {k: mask(v)[0] if isinstance(v, str) else v for k, v in line.items()}
        return json.dumps(line, ensure_ascii=False, default=str)


def config(level: int = logging.INFO) -> dict:
    """Every logger of the process to stdout as JSON, uvicorn's and arq's too: the
    config for `uvicorn.run` (whose access log the `request` line replaces) and for
    `setup`."""
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonFormatter}},
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler",
                "formatter": "json",
                "stream": "ext://sys.stdout",
            }
        },
        "root": {"handlers": ["stdout"], "level": level},
        "loggers": {
            **{
                name: {"handlers": [], "propagate": True}
                for name in ("uvicorn", "uvicorn.error", "uvicorn.access", "arq")
            },
            # At INFO it draws a progress bar on stderr for every search.
            "sentence_transformers": {"level": "WARNING"},
        },
    }


def setup(level: int = logging.INFO) -> None:
    logging.config.dictConfig(config(level))


class TraceIds:
    """ASGI middleware: a trace id for every HTTP request, in a context variable
    while the request runs, in the `X-Trace-Id` header of its response, and in the
    `request` log line written when the response has been sent (a stream too).

    A request that raises is logged here and answered with 500 and `error(trace_id)`
    as its JSON body: the app's own handler of errors runs outside every middleware,
    where the id is gone. One that raises after its response began is only logged."""

    def __init__(self, app, error: Callable[[str], bytes]):
        self.app = app
        self.error = error

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        trace_id = new_trace_id()
        token = TRACE_ID.set(trace_id)
        metrics.IN_FLIGHT.inc()
        start = time.perf_counter()
        status, started = 500, False

        async def send_with_id(message):
            nonlocal status, started
            if message["type"] == "http.response.start":
                status, started = message["status"], True
                message.setdefault("headers", [])
                message["headers"] = [
                    *message["headers"],
                    (HEADER, trace_id.encode()),
                ]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            log.exception("Internal error")
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            metrics.INTERNAL_ERRORS.labels(route).inc()
            if started:
                raise  # too late for another answer: the server closes it
            await send_with_id(
                {
                    "type": "http.response.start",
                    "status": 500,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": self.error(trace_id)})
        finally:
            seconds = time.perf_counter() - start
            # The route's template (`/jobs/{job_id}`), so that ids make no series of
            # their own; a path that matched no route is one series.
            route = scope.get("route")
            endpoint = getattr(route, "path", None) or "unmatched"
            metrics.IN_FLIGHT.dec()
            metrics.HTTP_REQUESTS.labels(endpoint, str(status)).inc()
            metrics.HTTP_SECONDS.labels(endpoint).observe(seconds)
            if not (endpoint in QUIET and status == 200):
                log.info(
                    "request",
                    extra={
                        "method": scope["method"],
                        "path": scope["path"],
                        "status": status,
                        "user": scope.get("state", {}).get("user"),
                        "latency_s": round(seconds, 3),
                    },
                )
            TRACE_ID.reset(token)
