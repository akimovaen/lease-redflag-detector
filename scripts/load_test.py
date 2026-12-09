"""What requests at once do to the running API and its worker (stage 4, scaling).

    # the API and one worker on a Redis of their own, with limits that let it run:
    REDIS_URL=redis://localhost:6379/15 RATE_LIMIT_PER_MIN=1000 DAILY_BUDGET_USD=5 \\
        make api                                  # and make worker, the same way
    BENCH_KEY=<a key of API_KEYS> uv run python scripts/load_test.py --name first \\
        --redis redis://localhost:6379/15         # or make load

The requests are those of the benchmark (evals/benchmark.toml): its first
`--questions` questions and its full checks. Each kind runs twice: one request after
another (serial), then all of them at once (parallel), so that the same requests
show what running together costs in time: the seconds of each request, the seconds
of the whole batch and the requests finished a minute. A check's wait in the queue
is the time from its POST to the first event of its trace. The answer cache of the
API is emptied before every question and before the parallel batch; the prompt cache
of the model is not, so the parallel batch reads what the serial one wrote.

With the defaults of the API one key could not do this: a key may make
`RATE_LIMIT_PER_MIN` requests a minute (4), and every request running reserves
`request_max_usd` ($0.05) of its `DAILY_BUDGET_USD` ($0.20), so four at most run at
once. Writes results/load/<date>_<name>/: requests.jsonl, summary.json, report.md.
"""

import argparse
import datetime
import json
import os
import statistics
import subprocess
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from benchmark import ANSWER_KEY, SET, STAGES, TASKS, ask, by_stage, check, trace

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "load"
KINDS = ("question", "check")
MODES = ("serial", "parallel")
CODE = ("src", "scripts", "configs", "prompts", "evals")  # what a run depends on


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def commit() -> str:
    """HEAD, marked when the code a run depends on was changed after it."""
    head = git("rev-parse", "--short", "HEAD")
    return head + "+uncommitted" if git("status", "--porcelain", "--", *CODE) else head


def one(client: httpx.Client, kind: str, what: str, text: str) -> dict:
    """A request, with the clock time it was sent and its trace read."""
    sent = time.time()
    got = ask(client, text) if kind == "question" else check(client, what)
    row = {"kind": kind, "item": what, "sent": round(sent, 3), **got}
    events = trace(got["trace_id"]) if got.get("trace_id") else []
    row["traced"] = bool(events)
    row.update(by_stage(events))
    if kind == "check" and events:
        row["queue_s"] = round(max(0.0, events[0]["time"] - sent), 3)
    return row


def batch(rows: list[dict]) -> dict:
    """The figures of one kind in one mode."""
    got = [r for r in rows if r["ok"]]
    out = {
        "n": len(rows),
        "ok": len(got),
        "failed": [r.get("status") for r in rows if not r["ok"]],
        "degraded": sum(1 for r in got if r.get("degraded")),
        "cached": sum(1 for r in got if r.get("cached")),
    }
    if not got:
        return out
    start = min(r["sent"] for r in rows)
    end = max(r["sent"] + r["e2e_s"] for r in got)
    e2e = [r["e2e_s"] for r in got]
    ttft = [r["ttft_s"] for r in got if r.get("ttft_s") is not None]
    queue = [r["queue_s"] for r in got if r.get("queue_s") is not None]
    traced = [r for r in got if r["traced"]]
    out |= {
        "wall_s": round(end - start, 3),
        "per_min": round(60 * len(got) / (end - start), 2),
        "e2e_s": {
            "p50": round(statistics.median(e2e), 3),
            "max": max(e2e),
        },
        "ttft_s_p50": round(statistics.median(ttft), 3) if ttft else None,
        "queue_s_max": max(queue) if queue else None,
        "cost_usd": round(sum(r["cost_usd"] for r in got), 4),
        "stage_s_median": {
            s: round(statistics.median(r["seconds"][s] for r in traced), 3)
            for s in STAGES
        }
        if traced
        else {},
    }
    return out


def summary(rows: list[dict]) -> dict:
    """By kind and mode, and what running together changed."""
    out = {}
    for kind in KINDS:
        modes = {
            m: batch([r for r in rows if r["kind"] == kind and r["mode"] == m])
            for m in MODES
            if any(r["kind"] == kind and r["mode"] == m for r in rows)
        }
        if not modes:
            continue
        s, p = modes.get("serial", {}), modes.get("parallel", {})
        # A failure, an answer of the local model or of the answer cache would
        # flatter one side: the change is shown only when every request reached Claude.
        clean = all(
            b.get("wall_s") and b["ok"] == b["n"] and not b["degraded"] + b["cached"]
            for b in (s, p)
        )
        if clean:
            modes["change"] = {
                "throughput_x": round(p["per_min"] / s["per_min"], 2),
                "e2e_p50_x": round(p["e2e_s"]["p50"] / s["e2e_s"]["p50"], 2),
            }
        out[kind] = modes
    return out


def report(name: str, info: dict, figures: dict) -> str:
    lines = [f"# Load: {name}", "", info["note"].strip(), ""]
    lines += [
        (
            f"Commit {info['commit']}, {info['date']}; one API process and "
            f"{info['workers']} worker(s) on one machine; the answer cache emptied "
            "before every question and before the parallel batch."
        ),
        "",
        (
            "| | requests (ok, degraded, cached) | batch, s | finished a minute "
            "| e2e p50, s "
            "| e2e slowest, s | first text p50, s | longest queue wait, s | $ |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]

    def cell(v):
        return "–" if v is None else v

    for kind in KINDS:
        for mode in MODES:
            b = figures.get(kind, {}).get(mode)
            if not b:
                continue
            e2e = b.get("e2e_s", {})
            failed = f"; failed {b['failed']}" if b["failed"] else ""
            lines.append(
                f"| {kind}s, {mode} "
                f"| {b['n']} ({b['ok']}, {b['degraded']}, {b['cached']}{failed}) "
                f"| {cell(b.get('wall_s'))} | {cell(b.get('per_min'))} "
                f"| {cell(e2e.get('p50'))} | {cell(e2e.get('max'))} "
                f"| {cell(b.get('ttft_s_p50'))} | {cell(b.get('queue_s_max'))} "
                f"| {cell(b.get('cost_usd'))} |"
            )
    lines += ["", "What running together changed (parallel against serial):", ""]
    for kind in KINDS:
        if change := figures.get(kind, {}).get("change"):
            lines.append(
                f"- {kind}s: {change['throughput_x']}× the requests finished a minute, "
                f"{change['e2e_p50_x']}× the seconds of a request (p50)."
            )
    lines += [
        "",
        "Median seconds by stage, from the traces:",
        "",
        "| stage | " + " | ".join(f"{k}s, {m}" for k in KINDS for m in MODES) + " |",
        "|---|" + "---|" * (len(KINDS) * len(MODES)),
    ]
    for s in STAGES:
        row = [
            str(cell(figures.get(k, {}).get(m, {}).get("stage_s_median", {}).get(s)))
            for k in KINDS
            for m in MODES
        ]
        lines.append(f"| {s} | " + " | ".join(row) + " |")
    lines += [
        "",
        (
            "A batch is the time from its first request sent to its last one done. "
            "A stage's seconds are summed over its calls, which may run at once. "
            "The parallel batch runs after the serial one, so the model's prompt "
            "cache is warm for it: its cost is not the cost of a cold start."
        ),
    ]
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
    parser.add_argument("--questions", type=int, default=8)
    parser.add_argument(
        "--workers", type=int, default=1, help="as started, for the report"
    )
    parser.add_argument("--only", choices=("questions", "checks"))
    args = parser.parse_args()
    key = os.environ.get("BENCH_KEY")
    if not key:
        raise SystemExit("BENCH_KEY: a key of the API's API_KEYS")
    if not args.redis:
        raise SystemExit(
            "--redis or REDIS_URL: the API's Redis, without which a question asked "
            "twice would be answered from its cache"
        )
    data = tomllib.loads(SET.read_text(encoding="utf-8"))
    tasks = {t["id"]: t for t in tomllib.loads(TASKS.read_text("utf-8"))["task"]}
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

    plan = {}
    if args.only != "checks":
        plan["question"] = [
            (q, tasks[q]["question"]) for q in data["questions"][: args.questions]
        ]
    if args.only != "questions":
        plan["check"] = [(lease, lease) for lease in data["checks"]]

    client = httpx.Client(base_url=args.url, headers={"X-API-Key": key}, timeout=600)
    rows = []
    for kind, items in plan.items():
        for what, text in items:
            if kind == "question":
                empty_cache()
            row = one(client, kind, what, text) | {"mode": "serial"}
            rows.append(row)
            print(
                kind, "serial", what, row.get("e2e_s"), row.get("cost_usd"), flush=True
            )
        empty_cache()
        with ThreadPoolExecutor(max_workers=len(items)) as pool:
            sent = [pool.submit(one, client, kind, *it) for it in items]
        for future in sent:
            row = future.result() | {"mode": "parallel"}
            rows.append(row)
            print(kind, "parallel", row["item"], row.get("e2e_s"), flush=True)

    info = {
        "name": folder.name,
        "note": args.note,
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "commit": commit(),
        "workers": args.workers,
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
