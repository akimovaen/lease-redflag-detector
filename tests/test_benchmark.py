import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from benchmark import SET, TASKS, by_stage, percentile, report, summary


def test_the_percentile_is_the_nearest_rank():
    values = [float(v) for v in range(1, 101)]
    assert percentile(values, 50) == 50 and percentile(values, 99) == 99
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0 and percentile([], 50) is None
    assert percentile([5.0] * 60, 99) == 5.0


def test_a_trace_gives_the_seconds_by_stage_and_the_tokens():
    events = [
        {"kind": "request"},
        {
            "kind": "model",
            "latency_s": 2.0,
            "input_tokens": 100,
            "output_tokens": 10,
            "cache_write_tokens": 4000,
            "cache_read_tokens": 0,
        },
        {"kind": "tool", "name": "extract_red_flags", "latency_s": 12.0},
        {
            "kind": "tool_model",
            "stage": "extraction",
            "latency_s": 11.7,
            "input_tokens": 13000,
            "output_tokens": 2700,
        },
        {"kind": "tool", "name": "draft_redline", "latency_s": 14.0},
        {
            "kind": "tool_model",
            "stage": "redline",
            "latency_s": 13.5,
            "search_s": 0.3,
            "generation_s": 13.2,
            "input_tokens": 9000,
            "output_tokens": 2800,
            "cache_read_tokens": 3000,
        },
        {
            "kind": "model",
            "latency_s": 3.0,
            "input_tokens": 50,
            "output_tokens": 300,
            "cache_read_tokens": 4000,
        },
    ]
    got = by_stage(events)
    assert got["seconds"] == {
        "agent_model": 5.0,
        "tools": 26.0,
        "extraction": 11.7,
        "redline_search": 0.3,
        "redline_model": 13.2,
    }
    assert got["tokens"] == {
        "input": 22150,
        "output": 5810,
        "cache_write": 4000,
        "cache_read": 7000,
    }


def row(kind, e2e, cost, **more):
    return {
        "kind": kind,
        "ok": True,
        "e2e_s": e2e,
        "ttft_s": e2e / 2,
        "cost_usd": cost,
        "traced": True,
        **by_stage([]),
        **more,
    }


def test_the_summary_keeps_the_cold_request_and_failures_apart():
    rows = [row("question", 30.0, 0.01, cold=True)]
    rows += [row("question", float(s), 0.002) for s in range(1, 11)]
    rows += [{"kind": "question", "ok": False, "e2e_s": None}]
    rows += [row("question", 99.0, 0.0, degraded=True)]  # the local model answered
    rows += [row("question", 0.5, 0.001, traced=False)]  # the API elsewhere
    rows += [row("check", 70.0, 0.014), row("check", 90.0, 0.016)]
    got = summary(rows)
    q = got["question"]
    assert q["n"] == 10 and q["failed"] == 1
    assert q["degraded"] == 1 and q["no_trace"] == 1  # counted, not in the figures
    assert q["e2e_s"]["p50"] == 5.0 and q["cost_per_1000_usd"] == 2.0
    assert got["check"]["cost_per_1000_usd"] == 15.0
    assert got["cold"]["e2e_s"] == 30.0  # not in the figures above
    text = report(
        "x",
        {"note": "", "commit": "c", "date": "d", "repeat": 3, "prompt_cache": "off"},
        got,
    )
    assert "| $ per 1000 | 2.0 | 15.0 |" in text and "Cold" in text
    assert "| 10 (1, 1, 1) |" in text and "do not add up" in text
    assert "| tokens uncached in / out |" in text and "their sum" in text
    assert "summed over its calls" in text


def test_the_set_is_as_its_header_says():
    data = tomllib.loads(SET.read_text(encoding="utf-8"))
    tasks = {t["id"]: t for t in tomllib.loads(TASKS.read_text("utf-8"))["task"]}
    assert len(data["questions"]) == len(set(data["questions"])) == 20
    for task_id in data["questions"]:
        task = tasks[task_id]
        assert task.get("user", "lawyer") == "lawyer"
        assert not task.get("requests_created") and "confirm" not in task
        assert "follow_up" not in task and "faults" not in task
        assert task["group"] != "injection"
    assert len(data["checks"]) == 3 and data["repeat"] == 3


def test_a_check_that_never_ends_is_given_up(monkeypatch):
    import benchmark

    class Client:
        def post(self, path, json):
            return SimpleNamespace(status_code=202, json=lambda: {"id": "j1"})

        def get(self, path):
            return SimpleNamespace(json=lambda: {"status": "queued"})

    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(benchmark.time, "perf_counter", lambda: float(next(clock)))
    monkeypatch.setattr(benchmark.time, "sleep", lambda s: None)
    got = benchmark.check(Client(), "lease_55572")
    assert got == {"ok": False, "status": 200, "e2e_s": None, "error": "no end"}
