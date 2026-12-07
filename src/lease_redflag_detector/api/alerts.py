"""The alerts Prometheus holds now, for the demo page (`GET /alerts`).

Prometheus scrapes `/metrics` and checks its rules (monitoring/alerts.yml); this asks
its API (`PROMETHEUS_URL`) which of them are pending or firing. The page cannot ask
Prometheus itself: its policy lets it talk to this server alone. No Prometheus set or
none answering is a state of the answer, not an error: the page shows it and the API
works on.
"""

import logging
import math

import httpx

log = logging.getLogger("lease_redflag_detector.api.alerts")

TIMEOUT_S = 2.0  # the page asks every 5 s
# The state of the last answer: every open page asks every 5 s, so a Prometheus that
# goes away is logged once, not on every request.
last_state: str | None = None


def transport() -> httpx.AsyncBaseTransport | None:
    """The network; the tests give a fake (`app.dependency_overrides`)."""
    return None


async def read(url: str, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    """`{"prometheus": "not configured" | "unavailable" | "ok", "alerts": [...]}`,
    each alert as `shown`."""
    if not url:
        return {"prometheus": "not configured", "alerts": []}
    try:
        async with httpx.AsyncClient(
            base_url=url, timeout=TIMEOUT_S, transport=transport
        ) as client:
            response = await client.get("/api/v1/alerts")
            response.raise_for_status()
            held = [shown(a) for a in response.json()["data"]["alerts"]]
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
        changed("unavailable", e)
        return {"prometheus": "unavailable", "alerts": []}
    changed("ok")
    return {"prometheus": "ok", "alerts": held}


def changed(state: str, error: Exception | None = None) -> None:
    """Log a change of the state of Prometheus, once."""
    global last_state
    if state == last_state:
        return
    if state == "unavailable":
        log.warning("Prometheus unavailable for the alerts: %s", error)
    elif last_state == "unavailable":
        log.info("Prometheus answers again")
    last_state = state


def shown(alert: dict) -> dict:
    """An alert of Prometheus by its name, state, value and annotations; one of
    another shape fails `read` as `unavailable`."""
    labels, notes = alert["labels"], alert.get("annotations") or {}
    try:
        value = round(float(alert.get("value")), 4)
    except (TypeError, ValueError):
        value = None
    if value is not None and not math.isfinite(value):  # NaN is no JSON
        value = None
    return {
        "name": labels.get("alertname", "?"),
        "state": alert.get("state", "?"),
        "severity": labels.get("severity"),
        "value": value,
        "summary": notes.get("summary", ""),
        "description": notes.get("description", ""),
        "since": alert.get("activeAt"),
    }
