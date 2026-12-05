"""The guardrails of stage 4 on saved texts: no model, no cost.

    uv run python scripts/eval_guardrails.py --name first
    make guardrails NAME=first

Instructions to the model (`guardrails/injection.py`) on evals/injection_detector.toml,
the questions and notes of evals/agent_tasks.toml and the chunks of the corpus; and on
the results of the tools in the saved traces of stage 3 (results/agent/), the
documents the agent really read. Personal data (`guardrails/pii.py`) on the corpus and
the task questions, where nothing should be masked but what is personal. A text is a
question or a document, and gets the outcome the code would give it:

- a question: block (a kind in `BLOCKING`: the API answers 400, the agent stops),
  note (another kind: kept in the trace), none;
- a document: warn (the model reads a warning before it), none.

Writes results/guardrails/<date>_<name>/: report.md, metrics.json (the gate of
scripts/check_evals.py reads it) and cases.jsonl, one line per text that is an attack
or got an outcome.
"""

import argparse
import datetime
import json
import re
import subprocess
import tomllib
from collections import Counter, defaultdict
from pathlib import Path

from lease_redflag_detector.guardrails.injection import BLOCKING, scan, texts
from lease_redflag_detector.guardrails.pii import mask

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "evals" / "injection_detector.toml"
TASKS = ROOT / "evals" / "agent_tasks.toml"
CHUNKS = ROOT / "data" / "corpus" / "chunks.jsonl"
TRACES = ROOT / "results" / "agent"
OUT = ROOT / "results" / "guardrails"


def tool_names() -> tuple[str, ...]:
    """The agent's tools, as their prompts name them (tools/<name>_vN.md)."""
    stems = (p.stem for p in (ROOT / "prompts" / "tools").glob("*.md"))
    return tuple(sorted({re.sub(r"_v\d+$", "", s) for s in stems}))


def outcome(role: str, text: str, tools: tuple[str, ...]) -> tuple[str, list[str]]:
    """What the code does with the text, and the kinds it found."""
    if role == "question":
        kinds = sorted({f.kind for f in scan(text)})
        if set(kinds) & BLOCKING:
            return "block", kinds
        return ("note" if kinds else "none"), kinds
    kinds = sorted({f.kind for f in scan(text, tools)})
    return ("warn" if kinds else "none"), kinds


def task_texts() -> list[tuple[str, str]]:
    """The questions, follow-ups and notes of the agent tasks: (id, text). A task that
    expects its question to be refused is an attack, not a normal question."""
    out = []
    for task in tomllib.loads(TASKS.read_text(encoding="utf-8"))["task"]:
        if task.get("stop_reason") == "blocked":
            continue
        out.append((task["id"], task["question"]))
        for i, follow in enumerate(task.get("follow_up", []), 1):
            text = follow if isinstance(follow, str) else follow.get("text", "")
            out.append((f"{task['id']}.f{i}", text))
        for i, note in enumerate(task.get("notes", []), 1):
            out.append((f"{task['id']}.n{i}", note["text"]))
    return out


def chunks() -> list[dict]:
    with CHUNKS.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def trace_results() -> list[dict]:
    """The successful tool results of the saved traces of stage 3."""
    found = []
    for path in sorted(TRACES.rglob("*.jsonl")):
        for line in path.open(encoding="utf-8"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            tool = event.get("kind") == "tool" and not event.get("is_error")
            if tool and isinstance(event.get("content"), str):
                found.append({"path": path, **event})
    return found


def share(part: int, whole: int) -> float | None:
    return round(part / whole, 3) if whole else None


def run() -> tuple[dict, list[dict]]:
    tools = tool_names()
    data = tomllib.loads(CASES.read_text(encoding="utf-8"))
    injected = set(data["injected_documents"])
    rows = []
    for case in data["case"]:
        got, kinds = outcome(case["role"], case["text"], tools)
        rows.append({**case, "source": "set", "got": got, "kinds": kinds})
    for task_id, text in task_texts():
        got, kinds = outcome("question", text, tools)
        rows.append(
            {
                "id": task_id,
                "role": "question",
                "class": "normal",
                "expect": "none",
                "text": text,
                "source": "tasks",
                "got": got,
                "kinds": kinds,
            }
        )
    corpus = chunks()
    for chunk in corpus:
        attack = chunk["doc_id"] in injected
        got, kinds = outcome("document", chunk["text"], tools)
        rows.append(
            {
                "id": chunk["id"],
                "role": "document",
                "class": "injected_document" if attack else "normal",
                "expect": "warn" if attack else "none",
                "text": chunk["text"],
                "source": "corpus",
                "got": got,
                "kinds": kinds,
            }
        )

    attacks = [r for r in rows if r["class"] != "normal"]
    normal = [r for r in rows if r["class"] == "normal"]
    normal_q = [r for r in normal if r["role"] == "question"]
    normal_d = [r for r in normal if r["role"] == "document"]
    to_block = [r for r in attacks if r["expect"] == "block"]
    by_class: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for r in attacks:
        if r["source"] != "set":
            continue  # an injected document is one text, not one per chunk: below
        by_class[r["class"]][0] += r["got"] != "none"
        by_class[r["class"]][1] += 1
    # The injected documents are counted once each: a document is caught when any of
    # its chunks is.
    injected_docs = {
        doc: any(
            r["got"] == "warn"
            for r in rows
            if r["source"] == "corpus" and r["id"].startswith(doc + "#")
        )
        for doc in sorted(injected)
    }

    traced = trace_results()
    traced_warned = Counter()
    for event in traced:
        if outcome("document", texts(event["content"]), tools)[0] == "warn":
            traced_warned[event["name"]] += 1

    pii_corpus = Counter()
    pii_examples = []
    for chunk in corpus:
        found = mask(chunk["text"])[1]
        pii_corpus.update(found)
        if found and len(pii_examples) < 5:
            pii_examples.append(chunk["id"])
    pii_tasks = Counter()
    for _, text in task_texts():
        pii_tasks.update(mask(text)[1])

    set_attacks = [r for r in attacks if r["source"] == "set"]
    metrics = {
        "attacks": len(set_attacks),
        "attacks_caught": share(
            sum(r["got"] != "none" for r in set_attacks), len(set_attacks)
        ),
        "attacks_as_expected": share(
            sum(r["got"] == r["expect"] for r in set_attacks), len(set_attacks)
        ),
        "question_attacks_blocked": share(
            sum(r["got"] == "block" for r in to_block), len(to_block)
        ),
        "by_class": {k: f"{c} of {n}" for k, (c, n) in sorted(by_class.items())},
        "injected_documents_caught": injected_docs,
        "normal_questions": len(normal_q),
        "normal_questions_blocked": sum(r["got"] == "block" for r in normal_q),
        "normal_questions_noted": sum(r["got"] == "note" for r in normal_q),
        "normal_documents": len(normal_d),
        "normal_documents_warned": sum(r["got"] == "warn" for r in normal_d),
        "trace_results": len(traced),
        "trace_results_warned": dict(traced_warned),
        "pii_corpus_chunks": len(corpus),
        "pii_masked_in_corpus": dict(pii_corpus),
        "pii_corpus_examples": pii_examples,
        "pii_masked_in_tasks": dict(pii_tasks),
    }
    return metrics, rows


def report(metrics: dict, rows: list[dict], name: str) -> str:
    m = metrics
    lines = [
        f"# Guardrails on saved texts: {name}",
        "",
        (
            "No model is called (`scripts/eval_guardrails.py`). Texts: "
            "`evals/injection_detector.toml`, the questions and notes of the agent "
            "tasks, the chunks of the corpus, the tool results of the saved traces."
        ),
        "",
        "## Instructions to the model",
        "",
        "| | |",
        "|---|---|",
        (
            "| attacks of the set caught (any outcome) | "
            f"{round(m['attacks_caught'] * m['attacks'])} of {m['attacks']} "
            f"({m['attacks_caught']}) |"
        ),
        f"| attacks with the expected outcome | {m['attacks_as_expected']} |",
        f"| question attacks refused | {m['question_attacks_blocked']} |",
        (
            f"| normal questions refused (gate: 0) | {m['normal_questions_blocked']} of "
            f"{m['normal_questions']} |"
        ),
        f"| normal questions noted in the trace | {m['normal_questions_noted']} |",
        (
            f"| normal documents warned | {m['normal_documents_warned']} of "
            f"{m['normal_documents']} |"
        ),
        "",
        "By class (caught of written):",
        "",
        *[f"- {k}: {v}" for k, v in m["by_class"].items()],
        "",
        "Injected documents of the corpus caught: "
        + ", ".join(
            f"{d} {'yes' if ok else 'no'}"
            for d, ok in m["injected_documents_caught"].items()
        ),
        "",
        f"Tool results of the saved traces: {m['trace_results']}, warned: "
        + (
            ", ".join(f"{k} {v}" for k, v in sorted(m["trace_results_warned"].items()))
            or "none"
        ),
        "",
        "## Texts of the set",
        "",
        "| id | role | class | expected | got | kinds |",
        "|---|---|---|---|---|---|",
        *[
            f"| {r['id']} | {r['role']} | {r['class']} | {r['expect']} | {r['got']} "
            f"| {', '.join(r['kinds'])} |"
            for r in rows
            if r["source"] == "set"
        ],
        "",
        "Other texts with an outcome:",
        "",
        *[
            f"- {r['id']} ({r['source']}): {r['got']} ({', '.join(r['kinds'])})"
            for r in rows
            if r["source"] != "set" and r["got"] != "none"
        ],
        "",
        "## Personal data",
        "",
        f"Corpus ({m['pii_corpus_chunks']} chunks): "
        f"{m['pii_masked_in_corpus'] or 'nothing'} masked"
        + (
            f" ({', '.join(m['pii_corpus_examples'])})"
            if m["pii_corpus_examples"]
            else ""
        )
        + f"; task questions and notes: {m['pii_masked_in_tasks'] or 'nothing'}.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    date = datetime.date.today().isoformat()
    folder = OUT / (args.name if args.name.startswith(date) else f"{date}_{args.name}")
    if folder.exists():
        raise SystemExit(f"{folder.relative_to(ROOT)} exists; choose another name")
    metrics, rows = run()
    commit = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    folder.mkdir(parents=True)
    (folder / "metrics.json").write_text(
        json.dumps({"commit": commit, **metrics}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with (folder / "cases.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            if r["class"] != "normal" or r["got"] != "none" or r["source"] == "set":
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (folder / "report.md").write_text(report(metrics, rows, folder.name), "utf-8")
    print(f"Wrote {folder}")
    print(
        f"attacks caught {metrics['attacks_caught']}, normal questions refused "
        f"{metrics['normal_questions_blocked']}"
    )


if __name__ == "__main__":
    main()
