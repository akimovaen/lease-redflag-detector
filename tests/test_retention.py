"""Traces kept TRACE_KEEP_DAYS days, then deleted by the worker (api/retention.py)."""

import asyncio
import os
import time
from types import SimpleNamespace

import pytest
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families
from pydantic import ValidationError
from test_api import FakeServices, client, close_clients, final  # noqa: F401

from lease_redflag_detector.api import app, metrics, retention
from lease_redflag_detector.api.worker import WorkerSettings, clean_traces

DAY = 86400.0
NOW = 1_800_000_000.0


def trace(folder, name, days_old, size=10):
    path = folder / name
    path.write_text("x" * size)
    os.utime(path, (NOW - days_old * DAY, NOW - days_old * DAY))
    return path


def value(name, **labels):
    return metrics.REGISTRY.get_sample_value(name, labels) or 0.0


def test_traces_older_than_the_days_kept_go_and_the_rest_stay(tmp_path):
    old = trace(tmp_path, "a.jsonl", 8)
    week = trace(tmp_path, "b.jsonl", 6.9, size=30)
    fresh = trace(tmp_path, "c.jsonl", 0, size=20)
    other = trace(tmp_path, "notes.txt", 30)  # not a trace
    before = value("traces_deleted_total")
    assert retention.clean(tmp_path, 7, now=NOW) == (1, 50)
    assert not old.exists() and week.exists() and fresh.exists() and other.exists()
    assert value("traces_deleted_total") - before == 1
    assert retention.size(tmp_path) == 50  # the two that stay, not notes.txt


def test_no_folder_of_traces_is_nothing_to_clean(tmp_path):
    assert retention.clean(tmp_path / "none", 7, now=NOW) == (0, 0)


def test_the_days_kept_come_from_the_env_and_are_two_at_least(monkeypatch):
    monkeypatch.setattr(app, "load_dotenv", lambda *a, **k: None)  # not your .env
    monkeypatch.setenv("API_KEYS", "")
    monkeypatch.setenv("TRACE_KEEP_DAYS", "3.5")
    assert app.Settings.from_env().trace_keep_days == 3.5
    monkeypatch.delenv("TRACE_KEEP_DAYS")
    assert app.Settings.from_env().trace_keep_days == retention.KEEP_DAYS
    monkeypatch.setenv("TRACE_KEEP_DAYS", "1")  # an action waits 48 hours
    with pytest.raises(ValidationError):
        app.Settings.from_env()


def test_the_worker_cleans_every_hour_and_when_it_starts(tmp_path):
    [job] = WorkerSettings.cron_jobs
    assert job.coroutine is clean_traces
    assert job.minute == 0 and job.run_at_startup
    old = trace(tmp_path, "a.jsonl", 3)
    os.utime(old, (time.time() - 3 * DAY, time.time() - 3 * DAY))
    ctx = {
        "services": SimpleNamespace(traces=tmp_path),
        "settings": SimpleNamespace(trace_keep_days=2.0),
    }
    asyncio.run(clean_traces(ctx))
    assert not old.exists()


def test_the_api_shows_no_copies_of_what_only_workers_measure():
    text = metrics.exposition({}).decode()
    for name in metrics.WORKER_ONLY:
        assert f"{name}" not in text, name


def test_the_api_measures_the_traces_when_asked_even_with_no_worker(tmp_path):
    services = FakeServices(tmp_path, final())
    services.traces.mkdir(parents=True, exist_ok=True)
    (services.traces / "old.jsonl").write_text("x" * 1234)
    r = client(services).get("/metrics")
    [got] = [
        s for f in text_string_to_metric_families(r.text) for s in f.samples
        if s.name == "traces_bytes"
    ]  # fmt: skip
    assert got.labels == {"process": "api"} and got.value == 1234
    # A worker's snapshot holds no copy of it: the API measures the disk.
    snapshot = generate_latest(metrics.REGISTRY).decode()
    merged = metrics.exposition({"w1": snapshot}).decode()
    assert 'traces_bytes{process="worker"' not in merged
