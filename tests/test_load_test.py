import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from benchmark import by_stage
from load_test import batch, report, summary


def row(kind, mode, sent, e2e, cost=0.01, **more):
    return {
        "kind": kind,
        "mode": mode,
        "item": "x",
        "ok": True,
        "sent": sent,
        "e2e_s": e2e,
        "ttft_s": 1.0 if kind == "question" else None,
        "cost_usd": cost,
        "traced": True,
        **by_stage([]),
        **more,
    }


def test_a_batch_runs_from_its_first_request_sent_to_its_last_one_done():
    rows = [
        row("check", "parallel", 100.0, 80.0, queue_s=0.5),
        row("check", "parallel", 100.2, 60.0, queue_s=2.0),
        row("check", "parallel", 100.4, 70.0, queue_s=1.0),
    ]
    got = batch(rows)
    assert got["wall_s"] == 80.0 and got["per_min"] == 2.25
    assert got["e2e_s"] == {"p50": 70.0, "max": 80.0}
    assert got["queue_s_max"] == 2.0 and got["cost_usd"] == 0.03
    assert got["ttft_s_p50"] is None and got["failed"] == []


def test_a_failed_request_is_counted_with_its_status_not_timed():
    rows = [
        row("question", "parallel", 0.0, 10.0),
        {
            "kind": "question",
            "mode": "parallel",
            "ok": False,
            "status": 429,
            "e2e_s": None,
            "sent": 0.0,
        },
    ]
    got = batch(rows)
    assert got["n"] == 2 and got["ok"] == 1 and got["failed"] == [429]
    assert got["wall_s"] == 10.0
    assert batch(rows[1:]) == {
        "n": 1,
        "ok": 0,
        "failed": [429],
        "degraded": 0,
        "cached": 0,
    }


def test_the_change_compares_the_same_requests_only_when_all_ended():
    serial = [row("check", "serial", t, 50.0) for t in (0.0, 50.0, 100.0)]
    parallel = [row("check", "parallel", 200.0, e) for e in (60.0, 70.0, 75.0)]
    got = summary(serial + parallel)
    # 3 in 150 s against 3 in 75 s; a request 50 s against 70 s
    assert got["check"]["change"] == {"throughput_x": 2.0, "e2e_p50_x": 1.4}
    failed = {
        "kind": "check",
        "mode": "parallel",
        "ok": False,
        "status": 500,
        "e2e_s": None,
        "sent": 200.0,
    }
    got = summary(serial + parallel[:2] + [failed])
    assert "change" not in got["check"]  # a failure would flatter the parallel batch
    text = report(
        "x",
        {"note": "", "commit": "c", "date": "d", "workers": 1},
        got,
    )
    assert "| checks, parallel | 3 (2, 0, 0; failed [500]) |" in text
    assert "1 worker(s)" in text and "prompt cache is warm" in text


@pytest.mark.parametrize("answered_by", ["degraded", "cached"])
def test_an_answer_not_from_claude_shows_and_stops_the_change(answered_by):
    serial = [row("question", "serial", t, 8.0) for t in (0.0, 8.0)]
    # the local model or the answer cache answers at once: a flattering batch
    parallel = [
        row("question", "parallel", 20.0, 8.0),
        row("question", "parallel", 20.0, 0.1, **{answered_by: True}),
    ]
    got = summary(serial + parallel)
    assert "change" not in got["question"]
    assert got["question"]["parallel"][answered_by] == 1
    text = report("x", {"note": "", "commit": "c", "date": "d", "workers": 1}, got)
    shown = "2 (2, 1, 0)" if answered_by == "degraded" else "2 (2, 0, 1)"
    assert f"| questions, parallel | {shown} |" in text


def test_a_run_on_changed_code_says_so(monkeypatch):
    import load_test

    answers = {"rev-parse": "abc1234", "status": " M scripts/load_test.py"}
    monkeypatch.setattr(load_test, "git", lambda *a: answers[a[0]])
    assert load_test.commit() == "abc1234+uncommitted"
    answers["status"] = ""
    assert load_test.commit() == "abc1234"


def test_a_run_needs_the_apis_redis(monkeypatch):
    import load_test

    monkeypatch.setenv("BENCH_KEY", "k")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setattr(sys, "argv", ["load_test.py", "--name", "x"])
    with pytest.raises(SystemExit, match="REDIS_URL"):
        load_test.main()
