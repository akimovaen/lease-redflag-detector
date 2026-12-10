# CLAUDE.md

Instructions for the coding agent (Claude Code) working in this repository.

## Project

Red flag detection in commercial leases for the lawyer of a landlord (offices and
retail, Ukraine). Stage 1 extracts fields and red flags, stage 2 proposes redlines
with sources (RAG), stage 3 turns it into an agent with tools and an own MCP server.
Red flags are judged from the landlord's side. See README.md, REPORT.md and
REFLECTION.md.

## Commands

- `uv sync` installs; Python ≥ 3.12. Keys only in `.env` (template: `.env.example`).
- `make lint`, `make test` before every commit; CI runs both.
- `make check` checks the saved runs against `evals/thresholds.toml`, no API calls.
- `make retrieval`, `make redline`, `make evals` call models or cost money: say what a
  run will cost before starting it.
- Stage 3: `make agent Q="…"` and every question of `make chat` cost about $0.001-0.004,
  a check of a lease about $0.011 (budget $0.05 a request), `make agent-evals` about $0.19 for all tasks (`ONLY=`,
  `REPEAT=`); `make mcp`, `make review`, `make notes`, `make candidates` and
  `make promote` call no model. The user is
  `AS_USER=` for the agent and the server, `BY=` for `make review` and `make notes`
  (configs/users.toml); not `USER` or `AS`, which are taken.
- Stage 4: `make api` and `make worker` (need Redis, `REDIS_URL`) or
  `docker compose up --build` (needs `ANTHROPIC_API_KEY` and `API_KEYS` in `.env`); a
  question through the API costs as in stage 3, a full check (`POST /checks`) about
  $0.011. The first compose start downloads about 3 GB of models. `make guardrails`
  and `make check-guardrails` call no model; the rules of `guardrails/injection.py`
  are frozen: a change is a post-hoc decision with its run (`evals/thresholds.toml`).
  `make bench` (the running API and worker, `BENCH_KEY` in the environment) costs
  about $0.15-0.25 a run; `make bench-table` calls no model. `make load` (the same
  set, one after another, then all at once) costs about $0.09; `make check-evals` (4
  leases x 3 full checks against `evals/check_expected.toml`) about $0.13. The demo page (`/demo`)
  and `/stats` call none either; what is asked on the page costs as through the API.
  The local model for when Claude is down needs `ollama serve` only for a live run;
  the tests use fakes. The alert's test is `promtool test rules
  monitoring/alerts_test.yml` (CI: `monitoring.yml`); `docker compose --profile
  monitoring up` adds a Prometheus, an Alertmanager and a receiver that logs the
  alerts (`docker compose logs receiver`), no model call of their own.
- Set `HF_HUB_DISABLE_IMPLICIT_TOKEN=1` for local runs that load Hugging Face models.
- Start Ollama only for a local run that needs it, and stop it afterwards.

## Confidential data — never break these

- The landlord's internal playbook lives only under `data/raw/` and is not public.
  Never put its text in code, prompts, the corpus or docs, and never paraphrase it.
  Only the ideas the user has approved may be used, in own words. Its structure and
  numbers stay out of the own policy.
- `data/raw/` and `.env` are never committed. The repository is public.
- The pseudonymization map (real names) stays local under `data/raw/`. Pseudonymize
  personal data before a document reaches the repo; strip author metadata from DOCX.
- Never print or log API keys.

## Evals and prompts

- No case-specific tuning: a prompt change must be a general rule, never a fix for
  one failing case. Ideas that are not implemented go to `docs/improvements.md`.
- Every eval or task set is reviewed by the user, who plays the landlord's lawyer in
  this project, before it counts. Mark
  drafts as unreviewed. A task from the lawyer's feedback goes in only through
  `make promote`, which checks the review and that the corrected answer fails it.
- Results vary between runs: compare configurations over several runs, not one.
- Do not claim what no run or test has shown. When a number is quoted, it comes
  from a saved run in `results/`.
- Prompts are versioned files under `prompts/`; a new version gets a new file and a
  `prompts/CHANGELOG.md` entry. Each run is saved to its own folder in `results/`.
- Stay within the budget agreed for the stage; report the spend after paid runs.
- A threshold changed after a run is recorded as a post-hoc decision, with the run
  that prompted it, in `evals/thresholds.toml` and the report.

## Working on a step

- Before a step or a pull request, explain its plan as a diff against the plan agreed
  earlier (re-read it, do not retell it from memory), so no agreed item is dropped.
- Before overwriting a file that is not committed yet, keep a copy of it; never open
  a file for writing before its new content is ready.
- In a mutation check, restore the broken file from its copy (`cp`, then `cmp`), never
  with `git checkout`, which also wipes work not yet committed.

## Git and CI

- Commit, push, open and merge pull requests only when the user asks.
- Never push while a CI run on the branch is in progress (`gh run list`); a push
  cancels it and wastes the paid fresh run.
- Work on a branch, never directly on `main`.
- A pull request that changes only documentation skips the paid fresh run in CI.

## Style

- Write code like the surrounding code: its naming, comment density and idioms.
  Ruff is the linter.
- Code, comments, docs and prompts are in English. The corpus and the model's
  answers are in Ukrainian.
