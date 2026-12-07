"""`GET /alerts` (api/alerts.py): the alerts of Prometheus for the demo page, on a fake
Prometheus: no network."""

import httpx
from test_api import (  # noqa: F401 - the fixtures come from test_api
    KEYS,
    LAWYER,
    FakeServices,
    client,
    close_clients,
    final,
)

from lease_redflag_detector.api import alerts, app
from lease_redflag_detector.api.app import Settings, get_settings

FIRING = {
    "labels": {"alertname": "DailySpendHigh", "severity": "demo", "instance": "x:8000"},
    "annotations": {"summary": "Over $0.06 today", "description": "0.0700 USD today."},
    "state": "firing",
    "activeAt": "2026-12-07T08:32:52Z",
    "value": "6.996391999999999e-02",
}
PENDING = {
    "labels": {"alertname": "ClaudeErrorsHigh", "severity": "page"},
    "annotations": {},
    "state": "pending",
    "value": "NaN",
}


def prometheus(handler, tmp_path, url="http://prometheus:9090"):
    """A client of the API whose Prometheus is `handler`."""
    api = client(FakeServices(tmp_path, final()))
    api.app.dependency_overrides[get_settings] = lambda: Settings(
        api_keys=KEYS, prometheus_url=url
    )
    api.app.dependency_overrides[alerts.transport] = lambda: httpx.MockTransport(
        handler
    )
    return api


def held(*alerts_held) -> dict:
    return {"status": "success", "data": {"alerts": list(alerts_held)}}


def answering(*alerts_held):
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json=held(*alerts_held))

    return handler, asked


def test_the_alerts_of_prometheus_are_shown_with_no_key(tmp_path):
    handler, asked = answering(FIRING, PENDING)
    r = prometheus(handler, tmp_path).get("/alerts")
    assert r.status_code == 200
    assert asked == ["http://prometheus:9090/api/v1/alerts"]
    assert r.json() == {
        "prometheus": "ok",
        "alerts": [
            {
                "name": "DailySpendHigh",
                "state": "firing",
                "severity": "demo",
                "value": 0.07,
                "summary": "Over $0.06 today",
                "description": "0.0700 USD today.",
                "since": "2026-12-07T08:32:52Z",
            },
            {
                "name": "ClaudeErrorsHigh",
                "state": "pending",
                "severity": "page",
                "value": None,  # NaN, which JSON cannot hold
                "summary": "",
                "description": "",
                "since": None,
            },
        ],
    }
    assert "lawyer" not in r.text and LAWYER["X-API-Key"] not in r.text


def test_no_alert_held_is_an_empty_list(tmp_path):
    handler, _ = answering()
    assert prometheus(handler, tmp_path).get("/alerts").json() == {
        "prometheus": "ok",
        "alerts": [],
    }


def test_without_prometheus_url_nothing_is_asked(tmp_path):
    handler, asked = answering(FIRING)
    r = prometheus(handler, tmp_path, url="").get("/alerts")
    assert r.json() == {"prometheus": "not configured", "alerts": []}
    assert asked == []


def test_a_prometheus_that_fails_is_unavailable_not_an_error_of_the_api(tmp_path):
    def down(request):
        raise httpx.ConnectError("refused", request=request)

    failing = [
        down,
        lambda request: httpx.Response(503, text="starting"),
        lambda request: httpx.Response(200, text="not json"),
        lambda request: httpx.Response(200, json={"status": "error"}),
        # alerts of another shape: no 500 either
        lambda request: httpx.Response(200, json=held({"labels": None})),
        lambda request: httpx.Response(200, json=held("DailySpendHigh")),
    ]
    for handler in failing:
        r = prometheus(handler, tmp_path).get("/alerts")
        assert r.status_code == 200
        assert r.json() == {"prometheus": "unavailable", "alerts": []}


def test_a_prometheus_that_goes_away_is_logged_once_and_so_is_its_return(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setattr(alerts, "last_state", None)
    up = True

    def handler(request):
        if up:
            return httpx.Response(200, json=held())
        raise httpx.ConnectError("refused", request=request)

    api = prometheus(handler, tmp_path)
    with caplog.at_level("INFO", logger="lease_redflag_detector.api.alerts"):
        for up in (True, False, False, False, True, True, False):
            api.get("/alerts")
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("WARNING", "Prometheus unavailable for the alerts: refused"),
        ("INFO", "Prometheus answers again"),
        ("WARNING", "Prometheus unavailable for the alerts: refused"),
    ]


def test_the_prometheus_url_comes_from_the_env(monkeypatch):
    monkeypatch.setattr(app, "load_dotenv", lambda *a, **k: None)  # not your .env
    monkeypatch.setenv("API_KEYS", "")
    monkeypatch.delenv("PROMETHEUS_URL", raising=False)
    assert Settings.from_env().prometheus_url == ""
    monkeypatch.setenv("PROMETHEUS_URL", "http://localhost:9090")
    assert Settings.from_env().prometheus_url == "http://localhost:9090"
