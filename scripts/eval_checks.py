"""The full check end to end: leases through the running API, scored against the red
flags and verdicts the lawyer expects (evals/check_expected.toml).

    # the API and the worker as for make bench (REDIS_URL of their own, limits raised)
    BENCH_KEY=<a key of the lawyer> uv run python scripts/eval_checks.py --name first
    # or make check-evals NAME=first; about $0.011 a check, 4 leases x 3 runs

Each lease is checked `--repeat` times (`POST /checks`, without submitting). The
trace of a check (data/agent/traces/, the API's on this machine) gives what it found:
the red flags of `extract_red_flags` and the verdict `draft_redline` gave each. A found
red flag is an item of the set when it has the item's type and its quote holds one of
the item's fragments; one that is no item is extra. Scores: the share of required
items found, the extra red flags a check, and the share of matched items whose verdict
is one the lawyer counts right (a red flag with no redline has no verdict: wrong).
What the final answer tells the lawyer is not scored. Writes
results/checks/<date>_<name>/: requests.jsonl, redlines.jsonl (each redline's verdict
and reasons), summary.json, report.md.
"""

import argparse
import datetime
import json
import os
import re
import statistics
import tomllib
from pathlib import Path

import httpx
from benchmark import check, trace
from load_test import commit

ROOT = Path(__file__).resolve().parents[1]
SET = ROOT / "evals" / "check_expected.toml"
OUT = ROOT / "results" / "checks"


def norm(text: str) -> str:
    """Lower case, one kind of apostrophe, words only: OCR'd punctuation differs."""
    text = text.lower().replace("’", "'").replace("ʼ", "'")
    return " ".join(re.sub(r"[^\w' ]", " ", text).split())


def tool_results(events: list[dict], name: str) -> list[tuple[dict, dict]]:
    """The arguments and the parsed result of each call of a tool that did not fail."""
    got = []
    for e in events:
        if e["kind"] != "tool" or e["name"] != name or e.get("error_kind"):
            continue
        try:
            data = json.loads(e["content"])
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            got.append((e["args"], data))
    return got


def redlines(events: list[dict]) -> list[dict]:
    """Each redline of the check with its reasons, kept so that a verdict can be
    read back without the trace (traces stay on the machine that ran the API)."""
    return [
        {
            "type": args.get("type"),
            "quote": args.get("quote", ""),
            "verdict": data.get("verdict"),
            "needs_decision": data.get("needs_decision"),
            "risk_reason": (data.get("risk_reason") or {}).get("text"),
            "findings": [f.get("text") for f in data.get("findings") or []],
        }
        for args, data in tool_results(events, "draft_redline")
    ]


def found_flags(events: list[dict]) -> list[dict]:
    """The red flags of the check's last extraction, each with the verdict of its
    redline (None when it got none)."""
    extractions = tool_results(events, "extract_red_flags")
    flags = (extractions[-1][1].get("red_flags") or []) if extractions else []
    verdicts = {(r["type"], norm(r["quote"])): r["verdict"] for r in redlines(events)}
    return [
        {**f, "verdict": verdicts.get((f["type"], norm(f["quote"])))} for f in flags
    ]


def score(lease: dict, flags: list[dict]) -> dict:
    """What one check of a lease found against its items."""
    items = lease["flag"]
    matched: dict[int, str | None] = {}
    extra = []
    for f in flags:
        quote = norm(f["quote"])
        hit = next(
            (
                i
                for i, item in enumerate(items)
                if item["type"] == f["type"]
                and any(norm(m) in quote for m in item["match"])
            ),
            None,
        )
        if hit is None:
            extra.append({"type": f["type"], "quote": f["quote"][:120]})
        else:
            matched.setdefault(hit, f["verdict"])  # the first of duplicates
    return {
        "required": sum(1 for item in items if item["required"]),
        "found_required": sum(1 for i in matched if items[i]["required"]),
        "missed": [
            item["clause"]
            for i, item in enumerate(items)
            if item["required"] and i not in matched
        ],
        "extra": extra,
        "verdicts": [
            {
                "clause": items[i]["clause"],
                "type": items[i]["type"],
                "verdict": v,
                "right": v in items[i]["verdicts"],
            }
            for i, v in sorted(matched.items())
        ],
    }


def summary(rows: list[dict]) -> dict:
    """All checks together, and each lease."""

    def figures(rs: list[dict]) -> dict:
        got = [r for r in rs if r["ok"]]
        verdicts = [v for r in got for v in r["verdicts"]]
        required = sum(r["required"] for r in got)
        return {
            "checks": len(rs),
            "failed": len(rs) - len(got),
            "required_found": f"{sum(r['found_required'] for r in got)} of {required}",
            "recall": (
                round(sum(r["found_required"] for r in got) / required, 3)
                if required
                else None
            ),
            "extra_per_check": (
                round(statistics.mean(len(r["extra"]) for r in got), 2) if got else None
            ),
            "verdicts_right": f"{sum(v['right'] for v in verdicts)} of {len(verdicts)}",
            "verdict_agreement": (
                round(sum(v["right"] for v in verdicts) / len(verdicts), 3)
                if verdicts
                else None
            ),
            "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rs), 4),
        }

    leases = sorted({r["lease"] for r in rows}, key=[r["lease"] for r in rows].index)
    return {
        "all": figures(rows),
        "by_lease": {
            lid: figures([r for r in rows if r["lease"] == lid]) for lid in leases
        },
    }


def report(name: str, info: dict, figures: dict, rows: list[dict]) -> str:
    a = figures["all"]
    lines = [
        f"# Full checks end to end: {name}",
        "",
        info["note"].strip(),
        "",
        (
            f"Commit {info['commit']}, {info['date']}; {info['repeat']} checks of each "
            "lease through the API, scored against `evals/check_expected.toml` "
            "(reviewed by the lawyer)."
        ),
        "",
        "| | required found | recall | extra a check | verdicts right | agreement | failed | $ |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for label, f in [("all", a), *figures["by_lease"].items()]:
        lines.append(
            f"| {label} | {f['required_found']} | {f['recall']} | {f['extra_per_check']} "
            f"| {f['verdicts_right']} | {f['verdict_agreement']} | {f['failed']} "
            f"| {f['cost_usd']} |"
        )
    lines += ["", "Each check:", ""]
    for r in rows:
        if not r["ok"]:
            lines.append(f"- {r['lease']} run {r['run']}: failed ({r.get('error')})")
            continue
        wrong = [
            f"{v['clause']} {v['verdict']}" for v in r["verdicts"] if not v["right"]
        ]
        lines.append(
            f"- {r['lease']} run {r['run']}: missed {r['missed'] or 'none'}; "
            f"extra {len(r['extra'])}"
            + (f" ({'; '.join(e['type'] for e in r['extra'])})" if r["extra"] else "")
            + f"; verdicts wrong: {', '.join(wrong) or 'none'}"
        )
    lines += [
        "",
        (
            "An optional item is not counted missing; its verdict counts when found. "
            "A red flag with no redline has no verdict and counts wrong. The red flags "
            "are those of the check's extraction; the verdicts those of its redlines "
            "(their reasons in `redlines.jsonl`). What the final answer tells the "
            "lawyer is not scored."
        ),
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True)
    parser.add_argument("--note", default="")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    key = os.environ.get("BENCH_KEY")
    if not key:
        raise SystemExit("BENCH_KEY: a key of the lawyer in the API's API_KEYS")
    leases = tomllib.loads(SET.read_text(encoding="utf-8"))["lease"]
    date = datetime.date.today().isoformat()
    folder = OUT / (args.name if args.name.startswith(date) else f"{date}_{args.name}")
    if folder.exists():
        raise SystemExit(f"{folder} exists; choose another name")

    client = httpx.Client(base_url=args.url, headers={"X-API-Key": key}, timeout=600)
    rows, reasons = [], []
    for n in range(1, args.repeat + 1):
        for lease in leases:
            got = check(client, lease["id"])
            events = trace(got["trace_id"]) if got.get("trace_id") else []
            row = {"lease": lease["id"], "run": n, **got}
            flags = found_flags(events)
            row.update(score(lease, flags))
            row["flags"] = flags
            row["ok"] = bool(got.get("ok") and events)
            rows.append(row)
            reasons += [{"lease": lease["id"], "run": n, **r} for r in redlines(events)]
            print(
                lease["id"], n, row.get("e2e_s"), row.get("cost_usd"),
                f"found {row['found_required']}/{row['required']}",
                f"extra {len(row['extra'])}", flush=True,
            )  # fmt: skip

    info = {
        "name": folder.name,
        "note": args.note,
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "commit": commit(),
        "repeat": args.repeat,
    }
    figures = summary(rows)
    folder.mkdir(parents=True)
    with (folder / "requests.jsonl").open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (folder / "redlines.jsonl").open("w", encoding="utf-8") as f:
        for r in reasons:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (folder / "summary.json").write_text(
        json.dumps({**info, **figures}, ensure_ascii=False, indent=2) + "\n", "utf-8"
    )
    (folder / "report.md").write_text(report(folder.name, info, figures, rows), "utf-8")
    print(f"Wrote {folder.relative_to(ROOT)}: ${figures['all']['cost_usd']:.4f}")


if __name__ == "__main__":
    main()
