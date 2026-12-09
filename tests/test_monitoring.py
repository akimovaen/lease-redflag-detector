"""The monitoring stack of compose (`--profile monitoring`): its wiring, and the
receiver that stands for the person on duty. The alert itself is tested by promtool
(monitoring/alerts_test.yml)."""

import importlib.util
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "monitoring"


def receiver():
    spec = importlib.util.spec_from_file_location(
        "receiver", MONITORING / "receiver.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_stack_starts_only_with_its_profile_and_is_wired_together():
    services = yaml.safe_load((ROOT / "compose.yaml").read_text())["services"]
    for name in ("prometheus", "alertmanager", "receiver"):
        assert services[name]["profiles"] == ["monitoring"], name
    for name in ("redis", "api", "worker"):
        assert "profiles" not in services[name], name  # up without the profile
    prometheus = yaml.safe_load((MONITORING / "prometheus.yml").read_text())
    assert prometheus["rule_files"] == ["alerts.yml"]
    [scrape] = prometheus["scrape_configs"]
    assert scrape["static_configs"][0]["targets"] == ["api:8000"]
    [sends] = prometheus["alerting"]["alertmanagers"]
    assert sends["static_configs"][0]["targets"] == ["alertmanager:9093"]
    alertmanager = yaml.safe_load((MONITORING / "alertmanager.yml").read_text())
    [route] = alertmanager["receivers"]
    assert route["webhook_configs"][0]["url"] == "http://receiver:8080/"
    assert route["webhook_configs"][0]["send_resolved"] is True
    # what the containers mount is in the repository
    for volume in [
        *services["prometheus"]["volumes"],
        *services["receiver"]["volumes"],
    ]:
        assert (ROOT / volume.split(":")[0]).exists(), volume


def test_the_receiver_logs_each_alert_as_one_line():
    payload = {
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "ClaudeErrorsHigh", "severity": "page"},
                "annotations": {
                    "summary": "Claude fails",
                    "description": "100% of the calls of Claude failed",
                    "runbook": "monitoring/README.md#claudeerrorshigh",
                },
                "startsAt": "2026-12-09T12:00:00Z",
                "endsAt": "0001-01-01T00:00:00Z",
            },
            {"status": "resolved", "labels": {"alertname": "Other"}},
        ],
    }
    got = receiver().lines(payload)
    assert [(g["status"], g["alert"]) for g in got] == [
        ("firing", "ClaudeErrorsHigh"),
        ("resolved", "Other"),
    ]
    assert got[0]["runbook"] == "monitoring/README.md#claudeerrorshigh"
    assert got[1]["summary"] is None and receiver().lines({}) == []
