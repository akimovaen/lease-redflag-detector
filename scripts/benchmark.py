"""What a request costs and how long it takes, through the running API (stage 4, PR 4).

    # the API and the worker on a Redis of their own, with limits that let it run:
    REDIS_URL=redis://localhost:6379/15 RATE_LIMIT_PER_MIN=1000 DAILY_BUDGET_USD=5 \\
        make api                                  # and make worker, the same way
    BENCH_KEY=<a key of API_KEYS> uv run python scripts/benchmark.py --name baseline \\
        --redis redis://localhost:6379/15 --cold   # or make bench

The requests are those of evals/benchmark.toml: the questions (`POST /ask/stream`,
timed to the first `text` event and to `done`) and the full checks (`POST /checks`,
timed to the job's end, read every second), each `repeat` times. The answer cache of
the API is emptied before every question (`--redis`, or REDIS_URL as the API reads
it: there is no run without it), so that each one reaches the model; an answer that
still came from it is counted apart. The prompt cache of the model is not emptied,
since it is what a lawyer asking within five minutes gets; whether a run used it is
read from the tokens it wrote and read. With `--cold` the first request, made just after the API started,
is kept apart and out of the figures.

The trace of every request (data/agent/traces/<trace id>.jsonl, the API's on this
machine) gives the time by stage: the agent's model, the tools, and inside the tools
the models of stages 1 and 2 and the redline's search; and the tokens, those the
prompt cache wrote and read too. Writes results/bench/<date>_<name>/: requests.jsonl,
summary.json, report.md. With 60 questions p99 is the largest but one or so: read it
as the tail, not as a measure. Below `MIN_TAIL` requests p95 and p99 would be the
slowest one: they are left out, and the slowest is shown as such.
"""

import argparse
import datetime
import json
import math
import os
import re
import statistics
import subprocess
import time
import tomllib
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
SET = ROOT / "evals" / "benchmark.toml"
TASKS = ROOT / "evals" / "agent_tasks.toml"
TRACES = ROOT / "data" / "agent" / "traces"
OUT = ROOT / "results" / "bench"
STAGES = ("agent_model", "tools", "extraction", "redline_search", "redline_model")
ANSWER_KEY = re.compile(r"cache:[0-9a-f]{64}")  # the API's (`api/limits.py`)
CHECK_WAIT_S = 600  # a job's own limit is 300 s; the rest is the queue
MIN_TAIL = 20  # requests, for p95 to differ from the slowest


def percentile(values: list[float], p: float) -> float | None:
    """Nearest rank: the smallest value with at least p % of them at or below it."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def by_stage(events: list[dict]) -> dict:
    """Seconds by stage and tokens of one request, from its trace."""
    seconds = dict.fromkeys(STAGES, 0.0)
    tokens = {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0}
    for e in events:
        if e["kind"] in ("model", "tool_model"):
            tokens["input"] += e.get("input_tokens", 0)
            tokens["output"] += e.get("output_tokens", 0)
            tokens["cache_write"] += e.get("cache_write_tokens", 0)
            tokens["cache_read"] += e.get("cache_read_tokens", 0)
        if e["kind"] == "model":
            seconds["agent_model"] += e["latency_s"]
        elif e["kind"] == "tool":
            seconds["tools"] += e["latency_s"]
        elif e["kind"] == "tool_model" and e["stage"] == "extraction":
            seconds["extraction"] += e["latency_s"]
        elif e["kind"] == "tool_model" and e["stage"] == "redline":
            seconds["redline_search"] += e["search_s"]
            seconds["redline_model"] += e["generation_s"]
    return {"seconds": {k: round(v, 3) for k, v in seconds.items()}, "tokens": tokens}


def spread(values: list[float]) -> dict:
    """p50, p95 and p99 (None below `MIN_TAIL` values) and the slowest."""
    tail = len(values) >= MIN_TAIL
    return {
        "p50": percentile(values, 50),
        "p95": percentile(values, 95) if tail else None,
        "p99": percentile(values, 99) if tail else None,
        "max": max(values, default=None),
    }


def summary(rows: list[dict]) -> dict:
    """Figures by kind of request: seconds, cost per 1000, tokens, stages."""
    out = {}
    for kind in ("question", "check"):
        mine = [r for r in rows if r["kind"] == kind and not r.get("cold")]
        # A degraded answer (the local model), one from the answer cache or one with
        # no trace to read would skew the figures: counted apart, left out.
        got = [
            r
            for r in mine
            if r["ok"] and not r.get("degraded") and not r.get("cached") and r["traced"]
        ]
        if not got:
            continue
        e2e = [r["e2e_s"] for r in got]
        ttft = [r["ttft_s"] for r in got if r.get("ttft_s") is not None]
        cost = [r["cost_usd"] for r in got]
        out[kind] = {
            "n": len(got),
            "failed": sum(1 for r in mine if not r["ok"]),
            "degraded": sum(1 for r in mine if r["ok"] and r.get("degraded")),
            "no_trace": sum(1 for r in mine if r["ok"] and not r["traced"]),
            "cached": sum(1 for r in mine if r["ok"] and r.get("cached")),
            "e2e_s": spread(e2e),
            "ttft_s": spread(ttft),
            "cost_per_1000_usd": round(1000 * statistics.mean(cost), 4),
            "tokens_mean": {
                k: round(statistics.mean(r["tokens"][k] for r in got))
                for k in got[0]["tokens"]
            },
            "stage_s_median": {
                s: round(statistics.median(r["seconds"][s] for r in got), 3)
                for s in STAGES
            },
        }
    cold = [r for r in rows if r.get("cold")]
    if cold:
        out["cold"] = {k: cold[0][k] for k in ("kind", "e2e_s", "ttft_s", "cost_usd")}
    return out


def trace(trace_id: str) -> list[dict]:
    path = TRACES / f"{trace_id}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def ask(client: httpx.Client, question: str) -> dict:
    """A question through the stream: seconds to the first text and to the end."""
    start = time.perf_counter()
    first, done, kind = None, None, None
    with client.stream("POST", "/ask/stream", json={"question": question}) as r:
        if r.status_code != 200:
            return {"ok": False, "status": r.status_code, "e2e_s": None}
        for line in r.iter_lines():
            if line.startswith("event: "):
                kind = line.removeprefix("event: ")
            elif line.startswith("data: "):
                if kind == "text" and first is None:
                    first = time.perf_counter() - start
                elif kind in ("done", "error"):
                    done = json.loads(line.removeprefix("data: "))
                    done["event"] = kind
    e2e = time.perf_counter() - start
    if not done or done.get("event") != "done":
        return {"ok": False, "status": 200, "e2e_s": round(e2e, 3), "error": done}
    return {
        "ok": True,
        "e2e_s": round(e2e, 3),
        "ttft_s": round(first, 3) if first is not None else None,
        "cost_usd": done["cost_usd"],
        "steps": done["steps"],
        "stop_reason": done["stop_reason"],
        "degraded": done.get("degraded", False),
        "cached": done.get("cached", False),
        "trace_id": done["trace_id"],
    }


def check(client: httpx.Client, lease_id: str) -> dict:
    """A full check through the queue: seconds to the job's end."""
    start = time.perf_counter()
    r = client.post("/checks", json={"lease_id": lease_id})
    if r.status_code != 202:
        return {"ok": False, "status": r.status_code, "e2e_s": None}
    job_id = r.json()["id"]
    while True:
        time.sleep(1.0)
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] in ("complete", "failed"):
            break
        if time.perf_counter() - start > CHECK_WAIT_S:  # no worker, or a stuck one
            return {"ok": False, "status": 200, "e2e_s": None, "error": "no end"}
    e2e = time.perf_counter() - start
    if job["status"] != "complete":
        return {"ok": False, "status": 200, "e2e_s": round(e2e, 3), "error": job}
    result = job["result"]
    return {
        "ok": True,
        "e2e_s": round(e2e, 3),
        "ttft_s": None,
        "cost_usd": result["cost_usd"],
        "steps": result["steps"],
        "stop_reason": result["stop_reason"],
        "degraded": result.get("degraded", False),
        "trace_id": result["trace_id"],
    }


def prompt_cache(figures: dict) -> str:
    """ "on" when the model's prompt cache wrote or read anything, as measured."""
    used = any(
        figures[kind]["tokens_mean"].get(k)
        for kind in ("question", "check")
        if kind in figures
        for k in ("cache_write", "cache_read")
    )
    return "on" if used else "off"


def report(name: str, info: dict, figures: dict) -> str:
    lines = [f"# Benchmark: {name}", "", f"{info['note']}".strip(), ""]
    lines += [
        (
            f"Commit {info['commit']}, {info['date']}; {info['repeat']} runs of each "
            "request; the answer cache emptied before each question; prompt caching: "
            f"{prompt_cache(figures)}."
        ),
        "",
        "| | questions | checks |",
        "|---|---|---|",
    ]
    q, c = figures.get("question", {}), figures.get("check", {})

    def cell(d, *keys):
        for k in keys:
            d = (d or {}).get(k)
        return "–" if d is None else d

    for label, keys in (
        ("requests counted (failed, degraded, no trace, cached)", None),
        ("e2e p50, s", ("e2e_s", "p50")),
        ("e2e p95, s", ("e2e_s", "p95")),
        ("e2e p99, s", ("e2e_s", "p99")),
        ("e2e slowest, s", ("e2e_s", "max")),
        ("to the first text shown p50, s", ("ttft_s", "p50")),
        ("to the first text shown p95, s", ("ttft_s", "p95")),
        ("$ per 1000", ("cost_per_1000_usd",)),
        ("tokens uncached in / out", None),
        ("tokens cache write / read", None),
    ):
        if label.startswith("requests"):
            row = [
                f"{d.get('n', '–')} ({d.get('failed', 0)}, {d.get('degraded', 0)}, "
                f"{d.get('no_trace', 0)}, {d.get('cached', 0)})"
                for d in (q, c)
            ]
        elif label.startswith("tokens"):
            pair = (
                ("input", "output")
                if "in /" in label
                else ("cache_write", "cache_read")
            )
            row = [
                " / ".join(str(cell(d, "tokens_mean", k)) for k in pair) for d in (q, c)
            ]
        else:
            row = [str(cell(d, *keys)) for d in (q, c)]
        lines.append(f"| {label} | {row[0]} | {row[1]} |")
    lines += [
        "",
        "Median seconds by stage:",
        "",
        "| stage | questions | checks |",
        "|---|---|---|",
    ]
    for s in STAGES:
        lines.append(
            f"| {s} | {cell(q, 'stage_s_median', s)} | {cell(c, 'stage_s_median', s)} |"
        )
    lines += [
        "",
        (
            "The first text shown is the first line the stream sends: often a short "
            "remark of the agent before its tools, not yet the answer. `tools` holds "
            "the time of every tool, the extraction and the redlines below it too: the "
            "rows do not add up. A stage's seconds are summed over its calls, which "
            "may run at once (parallel tools): then e2e, not the stages, shows the "
            "time saved. p95 and p99 need 20 requests at least; below, they would "
            "be the slowest one, shown apart. With the prompt cache the API counts the input in "
            "three parts: uncached (after the last mark of the cache), written to the "
            "cache, and read from it; the whole input is their sum."
        ),
    ]
    if cold := figures.get("cold"):
        lines += ["", f"Cold, the first request after the API started: {cold}."]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True)
    parser.add_argument("--note", default="")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--redis",
        default=os.environ.get("REDIS_URL"),
        help="the API's Redis, to empty its answer cache (default: REDIS_URL)",
    )
    parser.add_argument("--cold", action="store_true")
    parser.add_argument("--only", choices=("questions", "checks"))
    parser.add_argument("--repeat", type=int)
    args = parser.parse_args()
    key = os.environ.get("BENCH_KEY")
    if not key:
        raise SystemExit("BENCH_KEY: a key of the API's API_KEYS")
    if not args.redis:
        raise SystemExit(
            "--redis or REDIS_URL: the API's Redis, without which the repeats of a "
            "question would be answered from its cache"
        )
    data = tomllib.loads(SET.read_text(encoding="utf-8"))
    tasks = {t["id"]: t for t in tomllib.loads(TASKS.read_text("utf-8"))["task"]}
    repeat = args.repeat or data["repeat"]
    date = datetime.date.today().isoformat()
    folder = OUT / (args.name if args.name.startswith(date) else f"{date}_{args.name}")
    if folder.exists():
        raise SystemExit(f"{folder} exists; choose another name")

    import redis

    r = redis.Redis.from_url(args.redis)

    def empty_cache():
        """The API's answers only: a Redis shared with others keeps their keys."""
        for k in r.scan_iter("cache:*"):
            if ANSWER_KEY.fullmatch(k.decode()):
                r.delete(k)

    client = httpx.Client(base_url=args.url, headers={"X-API-Key": key}, timeout=600)
    plan = []
    for n in range(1, repeat + 1):
        if args.only != "checks":
            plan += [("question", q, n) for q in data["questions"]]
        if args.only != "questions":
            plan += [("check", lease, n) for lease in data["checks"]]
    rows = []
    for i, (kind, what, n) in enumerate(plan):
        if kind == "question":
            empty_cache()
            got = ask(client, tasks[what]["question"])
        else:
            got = check(client, what)
        row = {"kind": kind, "item": what, "run": n, **got}
        row["cold"] = args.cold and i == 0
        events = trace(got["trace_id"]) if got.get("trace_id") else []
        row["traced"] = bool(events)
        row.update(by_stage(events))
        if got.get("ok") and not events:
            print(f"  no trace of {got.get('trace_id')} in {TRACES}: is the API here?")
        rows.append(row)
        print(kind, what, n, row.get("e2e_s"), row.get("cost_usd"), flush=True)

    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    info = {
        "name": folder.name,
        "note": args.note,
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "commit": commit,
        "repeat": repeat,
    }
    figures = summary(rows)
    folder.mkdir(parents=True)
    with (folder / "requests.jsonl").open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    (folder / "summary.json").write_text(
        json.dumps({**info, **figures}, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    (folder / "report.md").write_text(report(folder.name, info, figures), "utf-8")
    spent = sum(r.get("cost_usd") or 0 for r in rows)
    print(f"Wrote {folder.relative_to(ROOT)}: ${spent:.4f}")


if __name__ == "__main__":
    main()
