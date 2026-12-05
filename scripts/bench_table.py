"""The before and after table of stage 4, PR 4: the benchmark runs of each config
(scripts/benchmark.py), read from their summary.json, into results/bench/README.md.

Each config ran the same set (evals/benchmark.toml) through the API; a config with
several runs shows each and their mean. The change is that of the last config against
the first, by the mean of their runs.

    uv run python scripts/bench_table.py
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "results" / "bench"

# config → its runs, the one before the changes first
CONFIGS = {
    "agent-haiku-v4 (before)": ["2026-12-05_baseline", "2026-12-05_baseline-r2"],
    "agent-haiku-v5 (prompt cache)": ["2026-12-05_prompt-cache"],
    "agent-haiku-v6 (+ parallel tools)": [
        "2026-12-05_parallel-tools",
        "2026-12-05_parallel-tools-r2",
    ],
}

# column → how to read it from a summary
COLUMNS = {
    "questions $/1000": ("question", lambda s: s["cost_per_1000_usd"]),
    "questions p50 s": ("question", lambda s: s["e2e_s"]["p50"]),
    "questions p95 s": ("question", lambda s: s["e2e_s"]["p95"]),
    "first text p50 s": ("question", lambda s: s["ttft_s"]["p50"]),
    "checks $/1000": ("check", lambda s: s["cost_per_1000_usd"]),
    "checks p50 s": ("check", lambda s: s["e2e_s"]["p50"]),
    # nine checks a run: a p95 would be the slowest of them, so the slowest it is
    "checks slowest s": ("check", lambda s: s["e2e_s"]["max"]),
}


def load(run: str) -> dict:
    return json.loads((BENCH / run / "summary.json").read_text("utf-8"))


def values(summary: dict) -> dict[str, float]:
    return {name: read(summary[kind]) for name, (kind, read) in COLUMNS.items()}


def failed(summary: dict) -> str:
    return " / ".join(
        str(summary[kind]["failed"] + summary[kind]["degraded"])
        for kind in ("question", "check")
    )


def fmt(value: float) -> str:
    return f"{value:.2f}" if value < 100 else f"{value:.0f}"


def table(configs: dict[str, list[str]]) -> str:
    head = ["config", "run", *COLUMNS, "failed q / c"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    means = {}
    for config, runs in configs.items():
        rows = [(run, load(run)) for run in runs]
        for run, summary in rows:
            cells = [fmt(v) for v in values(summary).values()]
            lines.append(
                f"| {config} | [{run}]({run}/report.md) | "
                + " | ".join(cells)
                + f" | {failed(summary)} |"
            )
        means[config] = {
            name: mean(values(s)[name] for _, s in rows) for name in COLUMNS
        }
        if len(rows) > 1:
            cells = [f"**{fmt(v)}**" for v in means[config].values()]
            lines.append(
                f"| {config} | mean of {len(rows)} | " + " | ".join(cells) + " | |"
            )
    first, last = means[next(iter(configs))], means[list(configs)[-1]]
    # one request is no measure of a change
    change = [
        "–" if "slowest" in n else f"{100 * (last[n] / first[n] - 1):+.0f} %"
        for n in COLUMNS
    ]
    lines.append(
        f"| {list(configs)[-1]} against {next(iter(configs))} | means | "
        + " | ".join(change)
        + " | |"
    )
    return "\n".join(lines)


def readme(configs: dict[str, list[str]]) -> str:
    return f"""# Cost and latency before and after (stage 4, PR 4)

The benchmark of `scripts/benchmark.py`: the twenty questions and three full checks of
`evals/benchmark.toml`, each three times, through the API and the worker on an Apple
Silicon Mac, with Claude Haiku 5.5 and no fallback. A failed or degraded request is
counted apart and left out of the figures. Written by `scripts/bench_table.py` from
the runs' `summary.json`.

{table(configs)}

- **The prompt cache** (`agent-haiku-v5`, `rag-haiku-v6`) marks the system prompt
  with the tools and the end of the history in the agent's calls, and the
  instructions of a redline. It is what made the questions cheaper.
- **Parallel tools** (`agent-haiku-v6`) run the calls of a step without side effects
  at once, up to four: it is what made the checks faster. The redlines then start
  together and miss the cache their first one writes, so the checks gave back part of
  what the cache saved (`docs/improvements.md`).
- **The cache is always warm here.** The requests run back to back, so every request
  reads what the one before wrote. A lawyer asking once in a while (more than five
  minutes apart) pays for writing the cache in the first call of a request; then
  only the steps of that request read it. That case was not measured.
- **Two runs a config at most, and the tails move.** In the first run before, one
  question failed: Anthropic answered overloaded (529). In the second, one check of
  lease_55572 took 116 s and $0.023, as the agent read a section and drafted a fourth
  redline: the slowest check before is that one request.
- **What a run here cannot show.** Whether the answers are still right: the evals of
  stages 2 and 3 check that, on the same configs (`evals/thresholds.toml`).
"""


def main() -> None:
    path = BENCH / "README.md"
    path.write_text(readme(CONFIGS), "utf-8")
    print(f"Wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
