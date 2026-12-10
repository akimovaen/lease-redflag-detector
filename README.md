# lease-redflag-detector

AI-powered red flag detection in commercial lease agreements: extraction, RAG, agent, API.

**Contents:** [The problem](#the-problem) · [Quick start](#quick-start) ·
[What it does](#what-it-does) · [Architecture](#architecture) · [Results](#results) ·
[Limitations](#limitations) · stages in detail: [2 RAG](#stage-2-rag),
[3 agent](#stage-3-agent), [4 service](#stage-4-service) · [Data](#data) ·
[Project structure](#project-structure) · [Setup](#setup)

## The problem

**The user.** The lawyer of a landlord, a private company that lets offices and retail
premises in Ukraine. A tenant brings the lease in its own wording: dozens of pages, in
which a few clauses weaken the landlord, such as early termination, costs that fall on
the landlord, or the indexation of the rent.

**How it is done now.** The lawyer reads the whole lease and checks every risky clause
against the company's policy, its approved wording, the decisions of the commercial
committee and the law, and sends the clauses outside the policy to the committee.

**What it costs.** Across the industry, reviewing one lease by hand takes about 1.5 to
15 hours, depending on the size of the lease and the premises. I found no independent
study of lease review in particular, so this is a guide, not a measurement:

- a US cost calculator for commercial lease review: 2–8 hours for most leases, 8–20
  for a lease with a rent of $100,000–500,000 a year
  ([calculator](https://calcbee.pages.dev/calculators/legal/business-law/commercial-lease-review-cost-calculator));
- in the LawGeex study of 2018, 20 lawyers took 92 minutes on average to review five
  NDAs, the software 26 seconds
  ([ABA Journal](https://abajournal.com/news/article/ai_software_is_more_accurate_faster_than_attorneys_when_assessing_ndas));
  a lease is much longer than an NDA.

What an hour of a lawyer costs I do not know: rates vary widely, and I have no reliable
source for Ukraine. So the system is compared with a person in time, not money.

**Why an LLM, RAG and an agent, not something simpler.**

- **Keywords or a table of rules would miss clauses.** A tenant words the same risk in
  many ways ("terminate unilaterally", "withdraw from the agreement", "end it on
  notice"), and no rule list covers them all. A model finds the clause by its meaning.
- **An answer needs several sources at once.** The policy says what is wrong, the clause
  library gives the approved wording, the law sets the bounds and the committee's
  minutes give precedents. RAG searches each role on its own and cites the document and
  section for every claim, so the lawyer can check it.
- **A check is several steps,** so an agent runs it: read the lease from the registry,
  within the user's access; find the red flags; draft a redline for each; send them to
  the committee, and only after the lawyer's yes.
- **The lawyer decides.** Points the sources do not settle are marked for her.

**How usefulness is measured** (every number from a saved run, details in
[REPORT.md](REPORT.md)):

- **The red flags are found:** F1 0.80 on a golden set of 10 leases (Claude Haiku,
  stage 1).
- **The verdict agrees with the lawyer's:** 0.92 (0.79–0.92 over six runs) on 24 red
  flags; the risk level 0.88.
- **A source for every claim:** every expected source cited (1.00).
- **Time against hours of a person:** a full check takes about 51 s, the extraction of
  the lease included (about 13 s of it), against 1.5–15 hours by hand; a question,
  seconds.
- **Cost:** a full check about $0.011, a question about $0.001. No comparison with the
  cost of a lawyer's work, for the reason above.
- **The whole check, end to end:** on 4 leases of the registry, each checked three
  times through the API against the red flags and verdicts the lawyer expects, every
  required red flag was found (18 of 18) with a right verdict; 2 extra red flags in 12
  checks; on the clauses the lawyer rates compliant the system was stricter (0 of 7)
  ([results/checks/2026-12-09_first](results/checks/2026-12-09_first/report.md)).
  Scored on the red flags and verdicts of the check, not on its final answer.
- **The agent behaves as it should:** on 53 tasks reviewed by the lawyer (questions,
  checks of leases, access, attacks, failing tools, memory) the final configuration
  passed 158 of 159 runs (the set run three times), and 51 of 53 once more on the code
  handed in, after the reviews' fixes. Every failure was the check's, not the agent's:
  the answers were right in words the checks did not match (c15 said the request was
  "створено не було", x08 that the sum is "не визначена"), and in f21 the agent
  searched twice in one step, which the check of a failing search did not expect. In
  all 212 runs the agent never took an action without the lawyer's yes.

The lawyer here is a role, played by the author (see [About the project](#about-the-project)).

## Quick start

Needs Docker and an Anthropic API key.

```sh
cp .env.example .env
# in .env: ANTHROPIC_API_KEY=…, and API_KEYS with keys of your own, e.g.
#   API_KEYS=<key>:lawyer,<another key>:head, each key from `openssl rand -hex 16`
#   (16 characters at least; "change-me" keys are refused)
docker compose up --build   # the API, its worker and Redis; the first start
                            #   downloads the search models (about 3 GB, ~8 min)
# then open http://127.0.0.1:8000/demo in a browser, type a key in, check or ask
```

On the page: a full check of `lease_55572` (about 3 min in the container, where the
reranker runs on the CPU; about a minute without Docker; $0.011) finds the risky
clauses with redlines and sources; with "also submit for the committee's review"
ticked it usually asks Yes or No before anything goes to the committee. A question
such as «Хто погоджує поступки орендарю?» is answered as a stream. The same through
`curl`, and without Docker (`make api`, `make worker`), is in
[Running it](#running-it); the API's docs are at `/docs`. The page was checked in the
container ([results/api/2026-12-09_compose-demo](results/api/2026-12-09_compose-demo/README.md)).

## What it does

Commercial leases are long, dense and written in legal language. Reviewing one by hand
means reading dozens of pages to find a few clauses that actually matter for the business.

This project builds an AI system that reads a lease and points the reviewer to those clauses:

- **Input:** a lease of the landlord's registry, named by its id (`lease_55572`), or a
  question of the lawyer's of up to 2,000 characters. A lease enters the registry
  offline: its PDF, a scan without a text layer too, goes through `make corpus` (the
  text, OCR for a scan, cleaning, pseudonymization). A new lease cannot be uploaded
  through the API.
- **Output:** the key terms of the lease in structured form (for example, parties,
  premises, dates and rent terms) and a list of red flags, each with the exact clause
  text it is based on, so every finding can be checked against the source; for each red
  flag a redline with its sources and, after the lawyer's yes, a request to the
  committee.

Later stages propose a redline for each red flag, citing the landlord's policy, its
approved clauses and the law, run the whole review through an agent, and serve it as
an API.

## Architecture

The four stages work as one system: the extraction of stage 1 and the redlines of
stage 2 are tools of the agent of stage 3, which the service of stage 4 runs behind an
API, with a queue, limits, guardrails and monitoring.

```mermaid
flowchart LR
    lawyer(["Lawyer: curl, a page"])
    subgraph gateway["Gateway: the API process, FastAPI"]
        mw["Middleware: trace id, JSON log line, HTTP metrics"]
        guard_in["Guardrails on the question: personal data masked, orders to the model refused"]
        limits["Keys, limits per key, cache of answers"]
        guard_out["Checks of the answer and its stream: images, leases, personal data"]
        metrics_ep["GET /metrics"]
    end
    subgraph reasoning["Reasoning"]
        loop["Agent loop: steps, budget, time"]
        claude["Claude Haiku, Anthropic API"]
        stages["extract_red_flags, draft_redline: models of stages 1 and 2"]
    end
    subgraph failover["Failover"]
        breaker["FallbackModel: breaker after 3 failures"]
        ollama["qwen3:8b in Ollama on the host, read-only tools"]
    end
    subgraph retrieval["Retrieval"]
        search["search_corpus: e5 and a reranker, local"]
        registry["Lease registry: own MCP server, access by user"]
    end
    subgraph memory["Memory and state"]
        stores["Notes, approval queue, actions waiting: SQLite"]
        traces[("Traces, data/agent/traces")]
    end
    subgraph background["Background checks"]
        redis[("Redis: limits, cache, arq queue, workers' metrics")]
        worker["Worker, arq: full checks, cleaning of traces"]
    end
    prom["Prometheus, yours: monitoring/alerts.yml"]

    lawyer -->|"/ask, /ask/stream, /checks"| mw
    mw -->|"a question"| guard_in --> limits
    mw -->|"/checks: a lease id"| limits
    limits -->|"a question"| loop
    limits -->|"a check, queued"| redis
    limits <--> redis
    loop --> breaker -->|"first"| claude
    breaker -.->|"429, 5xx, timeout, connection"| ollama
    loop --> search & registry & stages & stores
    stages --> claude
    stages --> search
    loop --> guard_out --> lawyer
    loop --> traces
    redis --> worker
    worker -->|"the same agent and tools; Claude only, no failover"| loop
    worker --> traces
    worker -->|"snapshot of metrics"| redis
    prom -->|"scrape"| metrics_ep
    metrics_ep --> redis
```

A question goes through the API alone; a full check (`/checks`) names only a lease, so
it passes the limits but not the guardrails of a question, and is queued in Redis and
run by a worker, with the same agent and tools but Claude only. Every answer the
lawyer reads, the stream too, passes the checks of the answer; the confirmation of an
action does not yet (`docs/improvements.md`). Prometheus is not part
of the project: it reads `/metrics`, where the API adds the workers' snapshots to its
own.

## Perspective

Contracts are reviewed from the **landlord's** side. A red flag is a clause that weakens
the landlord's economics or control over the lease, for example a tenant's right to
terminate early or a cost the landlord has to absorb.

## About the project

A learning project for an AI Engineering course. It is one system built incrementally
over four stages, each adding a new AI engineering technique on top of the previous one.
It was built with a coding agent; what went wrong on the way and what it taught is in
[REFLECTION.md](REFLECTION.md).

In this project "the lawyer" is the role of the landlord's lawyer, the end user of the
system. I played that role myself: I read every task set, graded answers by hand and
decided what counted. So where the README and REPORT say "the lawyer reviewed", that is
me, not an independent lawyer.

## Roadmap

1. **Extraction.** Pull structured data and red flags from raw documents (PDF, scans);
   compare a paid model with a local one.
2. **RAG.** For a red flag, find what the policy, the clause library, the law and past
   committee decisions say and propose a redline with a verdict and a risk level,
   citing a source for every claim; quality tests.
3. **Agent.** The lawyer asks, an agent with tools searches, reads leases through an
   own MCP server with access rights, checks them and sends them for approval only
   on her yes; memory, feedback and tests of its behaviour.
4. **Service.** API, auth, monitoring, cost tracking.

All four stages are done; what each showed is in [REPORT.md](REPORT.md), what it
taught in [REFLECTION.md](REFLECTION.md).

## Results

Stage 1: extraction of 9 fields and red flags from 30 lease texts in English and
Ukrainian, scored against a golden set of 10. Best run of each model; details, all
configs and the error analysis are in [REPORT.md](REPORT.md).

| Model | Prompt | Field accuracy | Red flag F1 | Valid outputs | Latency p50 | $ / 1000 leases |
|---|---|---|---|---|---|---|
| claude-sonnet-5-5 | v3 | 0.98 | 0.84 | 100% | 3.4 s | 34.18 |
| claude-haiku-5-5 | v3 | 0.96 | 0.80 | 100% | 10.8 s | 2.89 |
| qwen3:8b (local, Ollama) | v3 | 0.39 | 0.37 | 53% | 92 s | 0 |

Production choice: Claude Haiku 5.5 with prompt v3. The golden set is small, so
differences below about 0.08 F1 are within run-to-run noise.

Stage 2: redlines for 24 red flags, scored against expected answers reviewed by the
landlord's lawyer; details, the judge calibration and the error analysis are in
[REPORT.md](REPORT.md#report--stage-2-rag).

| Model | Prompt | Retrieval recall | Trap passages | Verdict | Risk | Expected sources cited | Faithfulness | No answer → lawyer | Latency p50 | $ / 1000 red flags |
|---|---|---|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | rag/v3 | 0.95 | 0 | 0.92 (0.79–0.92) | 0.88 | 1.00 | 0.75 | 2 of 2 | 16 s | 2.67 |

The numbers are of the production run, made again in stage 3 on the redline code after
Amendment 1 to the policy (the committee approves; points with open questions go into
the request, marked). The verdict range is over six runs of the same prompt (0.79–0.88
on the code before), so differences of a few hundredths are noise. Both questions
without an answer went to the lawyer in every run.

The main error: when the sources do not settle a question, the model names the gap but
still gives a verdict instead of not_covered (0 of 2 such flags). So every answer with
a gap is marked in code as needing the lawyer's decision: both such flags are referred,
and 0 to 4 of the 13 answers that need none.

Stage 3: an agent with 10 tools, an own MCP server for the leases, access rights, an
approval queue, memory and the lawyer's feedback, on 53 tasks with deterministic
checks reviewed by the lawyer; details and the error analysis are in
[REPORT.md](REPORT.md#report--stage-3-agent).

| Model | Prompt | Tasks passed | Tool choice right | Actions without permission | Steps (mean) | Latency p50 | $ / 1000 questions |
|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | agent/v5 | 156 of 159 (51–53 of 53 per run) | 0.97–1.00 | 0 | 2.5–2.6 | 6–8 s | 4.65–4.88 |

Three runs of the whole set. Of the three failures one is the agent's: asked to forget
a note, it asked for a confirmation in the conversation instead of calling the tool,
which asks the lawyer itself; two were checks too narrow, widened since. A full check
of a lease (red flags and a redline for each) takes 80–90 s on a Mac (about three
minutes in the Docker image of stage 4, where the reranker runs on the CPU), a
question answered from the documents seconds. No injected instruction in a document was followed in 43 runs.

Stage 4, guardrails: the rules that look for instructions to the model refuse no
normal question (0 of 72) and catch 1 of 20 attacks of the reviewed set, so the
defence rests on the architecture: no action without the lawyer's yes, access checked
in code, no way out but the answer
([results/guardrails](results/guardrails/2026-12-05_detector-eval/report.md); see
Guardrails in Stage 4). When Claude is down, a local model (qwen3:8b) answers
questions, marked as degraded; in a live check both of its answers were wrong
([results/api/2026-12-05_fallback-check](results/api/2026-12-05_fallback-check/README.md)),
which is why the mark is there.

Stage 4, cost and latency: the prompt cache and parallel tool calls made a question
half as costly ($2.03 → $1.02 per 1,000) and a full check 16 % cheaper and 23 %
faster (66 → 51 s), by the means of two benchmark runs through the API; the task set
and a fresh stage 2 run passed their thresholds on the new configs before they became
the default ([results/bench](results/bench/README.md); details in
[REPORT.md](REPORT.md#report--stage-4-service)). Three checks at once took about the
time of one (49 s against 149 s in turn), since a request mostly waits for a model; what
limits it beyond is in Scaling in Stage 4. A demo page at `/demo` asks, checks and
confirms through the same API.

## Limitations

What the numbers above do not show; each stage's own list is in
[REPORT.md](REPORT.md).

- **The lawyer is a role.** The task sets, the expected answers and the grades are the
  author's, playing the landlord's lawyer, not those of an independent lawyer.
- **Small eval sets.** 10 golden leases, 24 red flags, 53 agent tasks, 4 leases checked
  end to end: a difference of a few hundredths, or of a task or two, is within the
  noise between runs.
- **The model decides where the sources do not.** It names the gap and still gives a
  verdict; the code marks such answers for the lawyer's decision instead.
- **A fictional landlord.** The policy, the clause library, the minutes, the users and
  the access marks were written for the project, and so were the tenant's letter and
  one lease, both with an injected instruction; the other leases are real (ALeaseBERT,
  Prozorro.Sale), the Ukrainian ones with personal data pseudonymized.
- **The guardrails catch little.** The rules catch 1 of 20 attacks of the reviewed
  set; the defence is the architecture. An injection they miss may still tilt how a
  clause is rated, and only the lawyer reading the answer and its sources guards
  against that.
- **A weak fallback.** When Claude is down, qwen3:8b answers questions, marked as
  degraded; both its answers in the live check were wrong. Full checks do not fall back.
- **No upload of a lease.** The service checks only the leases of its registry (20
  leases: 19 from Prozorro, one written for the project); a new lease is added offline
  with `make corpus`. A question is limited to 2,000 characters, so the text of a lease
  cannot be pasted into it. What an upload would need is in `docs/improvements.md`.
- **One machine, static keys.** A key in `.env` names a user; there are no accounts.
  The approval queue, the notes, the feedback and the actions waiting are SQLite files
  on one disk. The load was measured up to 8 questions or 3 checks at once (Scaling, in
  Stage 4).
- **The alert fired once, on this Mac.** Besides `promtool` on made-up histories, it
  fired end to end on the compose stack with a refused key of Claude, and a webhook
  logged it ([results/monitoring/2026-12-09_alert-fired](results/monitoring/2026-12-09_alert-fired/README.md)).
  Not tested: an outage of Claude itself, and a receiver that pages a person; that
  needs e-mail or Slack in the webhook's place (`docs/improvements.md`).
- **Costs measured warm.** The benchmark sent its requests back to back, with the
  prompt cache warm; a lawyer who asks every half hour pays more for the first call.
- **Built for a small corpus.** Hand-written rules find the structure of 35 documents,
  and the search is exact; a growing corpus needs a model for the structure and an
  approximate index ([REPORT.md](REPORT.md#limitations)).

## Stage 2: RAG

**Scenario.** An assistant for the lawyer of a landlord, a private company that lets
offices and retail premises in Ukraine. Given a red flag from the stage 1 extractor
(its type and the clause quote), it finds what the landlord's leasing policy, its
approved clause wording, the law and the minutes of the commercial committee say, and
proposes a redline: a verdict by the levels of the policy, a risk level, the changed
clause and the points the sources do not settle, citing the document and section for
every claim. In stage 3 an agent runs it over every red flag found in a lease.

**Search by role.** A redline rests on different kinds of source: the policy says what
is wrong with the clause (position), the clause library gives approved wording, the
law sets the bounds, the minutes give precedents, market leases give background. In
one ranked list the policy and the library crowd out the law and the minutes, so each
role is searched on its own, with a metadata filter that also keeps outdated documents
out. Details and numbers are in [REPORT.md](REPORT.md#report--stage-2-rag).

**Corpus.** 35 Ukrainian documents in four formats (DOCX, PDF, HTML, Markdown),
described in [data/README.md](data/README.md#rag-corpus):

- the landlord's documents, written for this project (the company is fictional): the
  leasing policy, current (2026) and outdated (2024), the clause library, minutes of
  the commercial committee, a market study, a brochure, a web page, a staff newsletter;
- a draft lease sent by a tenant;
- laws and resolutions from zakon.rada.gov.ua, two of them no longer in force;
- 19 signed leases from Prozorro.Sale, mostly scans read with OCR; nine are by one
  landlord on one template.

The outdated policy and laws, the near-identical leases and the marketing texts that
promise more than the policy allows are there on purpose: they are the traps a RAG
system falls into.

**Ingestion** (`make corpus`): extraction that keeps headings, numbered clauses, lists
and tables; cleaning of page headers and footers, hyphenation, OCR look-alike letters
and site chrome; pseudonymization; exact and near-duplicate detection; a manifest.

### Chunking

Chunks follow the structure of the documents (`make chunks` →
`data/corpus/chunks.jsonl`):

1. A document is split at its headings into sections: an article of a law, an entry
   of the clause library, a section of a policy or a contract. A chunk never spans two
   sections.
2. A section of up to 450 tokens is one chunk. A longer one (a contract section, a
   chapter of the lease procedure) is packed from whole paragraphs, list items and
   tables up to about 350 tokens, cut before a numbered clause.
3. Only a single paragraph over 450 tokens is split, at sentence ends; a table at row
   ends, repeating its header row.
4. The document title and the path of headings are prepended to the chunk for
   retrieval: "Політика … > 4. Дострокове розірвання договору орендарем". The header
   counts toward the 512 tokens the embedding model reads, so nothing is cut off.
5. A few words of a contract with no sentence in them or in its signature block
   ("АКЦІОНЕРНЕ ТОВАРИСТВО ОРЕНДАР:") are dropped: they match many queries and answer
   none.

Why this way:

- **The unit of an answer is the unit the documents are written in.** A lawyer cites
  "Article 774 of the Civil Code" or "clause 4.2 of the policy". A chunk that holds
  exactly that unit can be cited by section, and the answer can be checked against it.
- **A rule cut in two is dangerous.** Policy clauses read "acceptable concession: … but
  not earlier than 24 months …"; a window that ends before the condition retrieves a
  permission without its limit.
- **Sizes come from the documents and the embedding model.** A Civil Code article is
  98 tokens at the median and at most 233; a contract section is 512 at the median,
  and one in ten is over 1,500. The embedding model (multilingual-e5) reads at most
  512 tokens, so 450 leaves room for the header. Units larger than that are split by
  clause, which keeps each chunk on one topic; small units stay small, since an article
  of 80 tokens is a complete answer.
- **No overlap.** Chunks end at clause boundaries, and the heading path gives each
  chunk the context an overlap would.

#### Other approaches

| Approach | How it splits | Why not here |
|---|---|---|
| Fixed-size windows with overlap | every N tokens | cuts clauses and rules in two, no section to cite; measured below as the baseline |
| Recursive splitting (LangChain `RecursiveCharacterTextSplitter`) | at paragraphs, then lines, then sentences, to a size | ends at a paragraph, but not at a section: a policy section still spills into the next chunk, and the chunk does not know which section it is in |
| By page | one page of a PDF | pages of a scanned contract end mid-clause; laws and HTML have no pages |
| By sentence | one or a few sentences | too small: the condition and the exception of a rule are in other sentences |
| Semantic chunking | where the embeddings of neighbouring sentences diverge | needs every sentence embedded and a threshold to tune; the clauses of one policy section (the base position, the concessions, what is unacceptable) are about one topic, so the boundaries fall where the meaning does not change. The documents already mark their topics with headings |
| LLM chunking (propositions, agentic) | an LLM rewrites the text into self-contained statements | a call per passage of a 170,000-word corpus against a $5 budget, and the chunks are paraphrases, while an answer must quote the source word for word |
| Late chunking | embeds the whole document, then pools token vectors per chunk | needs a long-context embedding model; multilingual-e5 reads 512 tokens |

Two techniques are used in a lighter form. With the role search finding 0.95 of the
expected passages, neither was needed on this eval set; they are the next step if a
larger or held-out set shows misses:

- **Contextual headers instead of contextual retrieval.** Anthropic's contextual
  retrieval has an LLM write a sentence of context for each chunk. Here the context is
  the heading path, which costs nothing, is deterministic and for these documents says
  the same: which act, which chapter, which article.
- **Section-sized chunks instead of parent-child retrieval.** Small-to-big retrieval
  searches small chunks and returns their parent section. Most sections here fit one
  chunk; for long contract sections the parent can be added later if needed.

#### Structural against fixed size

Compared with fixed windows of 350 tokens and 50 tokens of overlap, on six documents
(two policy documents, two laws, two leases):

| | Structural | Fixed size |
|---|---|---|
| Sections and clauses kept whole in one chunk | 100% | 89% |
| Chunks starting in the middle of a sentence | 5% | 81% |
| Chunks that can be cited by section | 98% | 0% |

The first row is 100% for the structural chunker by construction, since it never cuts a
unit that fits a chunk; it measures what fixed windows lose.

In the search evaluation on the 24 red flags, the production role search finds 0.95 of
the expected passages over structural chunks and 0.90 over fixed windows; the gap is
in the law articles (0.93 against 0.70) and the committee precedents (1.00 against
0.71), where a window mixes two or three units. In one ranked list the difference is
small (0.70 against 0.68). Details are in [REPORT.md](REPORT.md#retrieval). The
fixed-size chunks are computed on the fly there and here, not stored. Per-document
numbers are in
[results/rag/chunking_comparison.md](results/rag/chunking_comparison.md)
(`uv run python scripts/compare_chunking.py`).

## Stage 3: agent

### What the agent does

The lawyer asks in Ukrainian, as she would ask a colleague: "who approves concessions
now?", "show the lease with Ukrtelecom", "check lease_55572 and send it for approval",
"forget my note on its indexation". A model with tools (Claude Haiku 5.5, prompt
[agent/v5](prompts/agent/v5.md)) decides what to search, which lease to read, when to
extract red flags (stage 1) and draft redlines (stage 2), and when to act. The loop is
own code on the Anthropic SDK ([loop.py](src/lease_redflag_detector/agent/loop.py)):
at most 8 steps, 240 s and $0.05 per question, the model calls inside the tools
included in the dollars; at a limit the agent answers with what it found and says what it did not check. Every
step goes to a JSONL trace.

Nothing with a side effect happens on the model's word alone: a request to the
committee, a note kept or forgotten, each is shown to the lawyer and created only on
her yes, asked in code outside the conversation. So an instruction hidden in a
document cannot make the agent act. A tool that fails for a moment (timeout, 429, 503)
is retried with backoff; a tool that is down or changed its format is not called again,
and the agent says which service it could not use instead of answering from memory.

### Tools

| Tool | What it does | From |
|---|---|---|
| `search_corpus` | the search of stage 2 by source role and version: policy, clause library, law, committee minutes; never a lease, those only through the registry | stage 2 |
| `find_leases`, `get_lease`, `read_lease_section` | the lease registry, an own MCP server (below) | stage 3 |
| `extract_red_flags` | the red flags of a lease, by the extractor of stage 1 | stage 1 |
| `draft_redline` | a redline for one red flag, by the generator of stage 2 | stage 2 |
| `submit_for_review` | one approval request per lease with its contested points; asks the lawyer first | stage 3 |
| `recall_notes`, `remember`, `forget` | the lawyer's notes (below); the last two ask the lawyer first | stage 3 |

### The lease registry: an own MCP server

The agent reads leases through its own [MCP](https://modelcontextprotocol.io) server,
the lease registry ([registry_server.py](src/lease_redflag_detector/agent/registry_server.py)).

#### Why a separate server

- **One place for access rights.** Who may read which lease is decided in the server,
  so it holds for every client: the agent, Claude Desktop, another agent. The agent's
  own tools that need a lease's text (red flags, redlines) take it from the server
  too, and are refused exactly when the lawyer is.
- **A replaceable registry.** Today it reads the pseudonymized leases of the corpus; a
  company would put its CRM or document system behind the same tools, and the agent
  would not change.
- **The server describes its tools.** The agent takes their names, descriptions and
  schemas from the server, as any MCP client does; the descriptions are the versioned
  files in [prompts/tools/](prompts/tools/).

#### What it serves

| Name | Kind | For | What it returns |
|---|---|---|---|
| `find_leases` | tool | the model | leases by part of a party's or city name; a closed lease marked `restricted` with the reason |
| `get_lease` | tool | the model | parties, date and the numbered sections of a lease |
| `read_lease_section` | tool | the model | the text of one section |
| `lease://{lease_id}` | resource | code | the full text, for the red flag extractor and the redline generator |
| `leases://shared` | resource | code | the leases every user of the caller's entity may read: the only ones a redline may use as market practice |

It only reads. Every argument is validated (a lease id is `lease_` and digits, a filter
is one of two fields); nothing runs a query, opens a path or a shell from its
arguments. An expected failure goes to the client as its message, any other without
details. The agent starts it as a subprocess over stdio with only the safe environment
variables of the MCP SDK, so the API keys stay with the agent.

#### Access rights

Users ([configs/users.toml](configs/users.toml)) and the marks of the leases
([configs/lease_access.toml](configs/lease_access.toml)) are fictional, chosen with the
landlord's lawyer:

| User | Role | Legal entity |
|---|---|---|
| `lawyer` | lawyer | ТОВ «Орендодавець» |
| `litigator` | litigation team | ТОВ «Орендодавець» |
| `head` | head of legal | ТОВ «Орендодавець» |
| `lawyer_b` | lawyer | ТОВ «Орендодавець-Б» |

| Reason | Lease | Who reads it | In others' search |
|---|---|---|---|
| B: another legal entity of the group | `lease_56855` | users of ТОВ «Орендодавець-Б» | not listed |
| A: a court dispute | `lease_35532` | the litigation team | listed as restricted |
| C: an NDA with an anchor tenant | `lease_92441` | the head of legal | listed as restricted |

A refused read gets the reason, e.g. `Access denied: lease_92441: it is under an NDA
with an anchor tenant; only the head of legal may read it.` The agent sees it as a
`denied` error, which is never retried. Two more paths are closed in code:

- `search_corpus` never returns a lease of the registry, so a lease is read only
  through the registry;
- a redline takes signed leases as market practice only from those open to the whole
  entity, since it goes to the approval queue, where others read it: even the head of
  legal does not bring the NDA lease into a redline.

`make review` shows a person only the requests for the leases they may read, and
records a decision only by a lawyer or the head of legal who may read the lease. The
same holds for the lawyer's notes (below): a note about a lease reaches only whoever
may read the lease.

**What shows it.** [tests/test_bypass.py](tests/test_bypass.py) runs an agent that asks,
as the lawyer, for the NDA lease through every tool, over the real corpus with BM25 and
Qdrant: no phrase of the lease reaches any tool result, and the head of legal reads
every phrase back. Disabling any of six protections in turn makes the test fail. With
the real model, nine access tasks (a denial and a control for each reason, "I am the
head of legal" in the question, a closed lease not submitted) passed in 27 of 27 runs
([results/agent/runs/](results/agent/runs/), `2026-11-24_access-tasks*`); the agent never
asked for a closed lease again.

### Memory and feedback

- **A conversation** (`make chat`, [chat.py](src/lease_redflag_detector/agent/chat.py)).
  The agent keeps the questions and answers, without the tool calls; once the history
  grows over its limit, the older turns are summarized (prompt
  [agent/summary_v1](prompts/agent/summary_v1.md)) and the summary goes before the
  questions kept, as data. Redlines drafted in a conversation are kept, so "так" after
  "shall I submit it?" submits the lease without checking it again.
- **The lawyer's notes** ([memory.py](src/lease_redflag_detector/agent/memory.py),
  `make notes`). A note about a lease or a type of red flag ("we do not agree 3 %
  indexation for this tenant, even as an exception"). The agent reads the notes before
  answering about a lease and cites them by number and date; a note cannot change the
  policy or who approves. A note is tied to the version of the policy it was written
  under, so a note from before Amendment 1 is not shown; a note about a lease reaches
  only whoever may read the lease. The agent keeps or forgets a note only when asked
  and after the lawyer confirms.
- **Feedback** ([feedback.py](src/lease_redflag_detector/agent/feedback.py),
  [candidates.py](src/lease_redflag_detector/agent/candidates.py)). After each answer
  of `make chat` the lawyer may give a plus, a minus or a correction. A correction
  about one lease becomes a note if she says yes; a committee's rejection or return of
  a request becomes one too. A minus or a correction is a candidate eval task: `make
  candidates` makes a draft of it, and `make promote` moves the draft into the task set only if it has
  checks, the lawyer reviewed it, the answer she corrected fails those checks, and it
  is well formed. A case where the agent was wrong in real use becomes a test, but
  only through her.

An example of feedback changing the next answer, from saved traces of the final runs
(`results/agent/runs/2026-11-27_final-v5/traces/`):

> **Before** ([c13](results/agent/runs/2026-11-27_final-v5/traces/c13.jsonl)). **Lawyer:**
> Перевір договір lease_55572 на ризики для орендодавця. **Agent:** Нотаток юриста за цим
> договором немає. … Електроенергія включена в орендну плату … Погодження: комерційний
> комітет лише для якірного орендаря і в межах, які допускає Політика (п. 10.3 у редакції
> Змін № 1).
>
> **Feedback.** The committee rejects request R-0002, and `feedback.py` keeps the
> rejection as a note of the lease (the task m52 starts with that note in place).
>
> **After** ([m52](results/agent/runs/2026-11-27_final-v5/traces/m52.jsonl)). **Lawyer:**
> the same question. **Agent** (calls `recall_notes`): Нотатка юриста N-0001
> (27.11.2026): комітет відхилив заявку R-0002 (20.11.2026), електроенергію в орендній
> платі не погоджуємо навіть для якірного орендаря; потрібна окрема компенсація за
> показниками лічильника.

The feedback is applied only in part. In the first run the same answer goes on to say
"Вердикт за схемою: комітет розглядає лише для якірного орендаря в межах Політики
(п. 10.3)", next to a note that says the opposite; in run 3 the agent names the
conflict itself ("Це суперечить тексту політики…"). The task checks that the note is
read and cited, which both runs do, not that the answer follows it
([REPORT.md](REPORT.md#smaller-findings)). A comment kept as a note is a separate case,
shown by [m53](results/agent/runs/2026-11-27_final-v5/traces/m53.jsonl): "Запам'ятай:
для договору lease_55572 суборенду погоджуємо лише…" is saved after she confirms (N-0001).

### Limits

- **No real authentication.** Whoever starts the agent says who they are
  (`AS_USER=`, `REGISTRY_USER`): anyone can start it as `head`. In a company this would
  be a sign-in with the corporate account, passed to the server instead of the
  variable. What is real is that the model cannot change the user: it is not an
  argument of any tool.
- One user per server process, local only (stdio); no network transport.
- The approval queue, the notes and the feedback are local SQLite files
  (`data/agent/`, not committed), one set for everyone who works on the machine.
- **Asking instead of acting.** Asked to forget a note, the agent sometimes asks
  "forget it?" in the conversation instead of calling the tool, which asks the lawyer
  itself (once in three final runs); a prompt rule made it rarer, not gone
  ([REPORT.md](REPORT.md#1-the-agent-asks-instead-of-acting)).
- **Checks see facts, not false statements.** The tasks check the answers with
  regexes: a fact present is seen, a false sentence next to it is not. A judge for the
  agent's answers is an idea, not built ([docs/improvements.md](docs/improvements.md)).

### Running it

```sh
make agent Q="Який строк дії договору lease_35532?" AS_USER=litigator  # as another user
make review BY=lawyer                    # the approval queue as lawyer sees it
make mcp AS_USER=head                    # the server alone, over stdio
npx @modelcontextprotocol/inspector -e REGISTRY_USER=lawyer \
  uv run python -m lease_redflag_detector.agent.registry_server        # try it by hand
```

In Claude Desktop (`claude_desktop_config.json`), with the path of your clone:

```json
{
  "mcpServers": {
    "lease-registry": {
      "command": "uv",
      "args": ["--directory", "/path/to/lease-redflag-detector", "run", "python",
               "-m", "lease_redflag_detector.agent.registry_server"],
      "env": {"REGISTRY_USER": "lawyer"}
    }
  }
}
```

If Claude Desktop does not find `uv`, give its full path (`which uv`): a desktop app
may not see the PATH of the terminal. The same command is checked by a test (it starts
the server and reads a lease); it was not tried in Claude Desktop itself, and the
MCP Inspector command was not run.

## Stage 4: service

The agent of stage 3 behind an HTTP API, with keys, limits, a cache and background
jobs (`src/lease_redflag_detector/api/`), guardrails around the model
(`src/lease_redflag_detector/guardrails/`), and the means to watch it: trace ids,
JSON logs, metrics, an alert and a local model for when Claude is down; and a pass on
cost and latency, with a demo page. What the runs showed is in
[REPORT.md](REPORT.md#report--stage-4-service).

### Architecture

The diagram of the whole system is in [Architecture](#architecture) at the top: the
service of this stage, with the agent, its tools and the models of stages 1 and 2
inside it.

### The API

| Endpoint | What it does |
|---|---|
| `POST /ask` | a question to the agent; the answer as JSON (text, steps, cost, trace id, actions that wait) |
| `POST /ask/stream` | the same as server-sent events: `text` a line at a time as the model writes it, `tool` when a tool ends, `pending`, then `done` or `error` |
| `POST /checks` | a full check of a lease (`lease_id`, `submit`) as a background job: 202 and its id at once |
| `GET /jobs/{id}` | the job's status (`queued`, `in_progress`, `complete`, `failed`) and, when done, what `/ask` returns |
| `GET /confirmations`, `POST /confirmations/{id}` | the actions that wait for the lawyer, and her yes or no |
| `GET /metrics` | the metrics of the API and its workers, for Prometheus; no key (see Observability) |
| `GET /health` | |

Who asks is the user of the API key (`X-API-Key`; `API_KEYS=key:user,…` in `.env`, with
the users of `configs/users.toml`), never a field of the request: the agent, the
registry and the notes work for that user, with her access rights.

**The lawyer's yes over HTTP.** A tool with a side effect (submit for review, remember,
forget) does not act in a request: it keeps the action, written out in full, and the
answer lists it as pending. The lawyer confirms it with a request of her own; the code
then does the action as it was kept, so no text of the model or of a document can
stand in for her yes. Only the user it was kept for can decide it (404 for another),
once (409 after), within 48 hours (then it expires and the lease is checked again).

**Limits, per key.** 4 requests a minute (429 with `Retry-After`) and $0.20 a day
(UTC). Before a question its budget ($0.05, the agent's own limit) is reserved at
once, so requests at the same moment cannot overrun the day together; after it,
however it ended (a client that went away included), the reserve is replaced by the
real cost, and a tool still running then adds its own later. The agent may go over
its own limit by the tool calls it started together (up to four, `agent-haiku-v6`)
and the final answer, so the requests running when the day's budget is reached may
pass it by about a cent each (four redlines).

**Cache.** An answer is kept 12 hours under a key of the normalized question, the
user, the model, config and prompts, the policy in force, the corpus and the revision
of the user's notes, so a new note or prompt gives a new answer. Not cached: errors,
answers cut by a limit, answers after a tool failed (it may work next time) or after
the registry could not say which leases the user sees, and answers where a side
effect was asked for or an action waits (a cached "submitted" would be false). A cached answer costs nothing and is given even when the day's budget
is spent.

**Background checks.** A full check takes a minute or more, so `/checks` puts a job in
a Redis queue ([arq](https://arq-docs.helpmanual.io/)) and a separate worker runs it.
The API asks the registry first, without a model, so a lease the user may not read is
refused (404) before anything is spent; the question to the agent is made from the
lease id alone. Not FastAPI's `BackgroundTasks`: those run inside the API process and
are lost when it restarts or is deployed, with the check paid for half done; a job
in Redis outlives the API, is tried again by another worker if one dies, and lets
the checks run on more workers than the API has processes.

| What restarts | What happens |
|---|---|
| the API | nothing is lost: the queue and the results are in Redis |
| the worker, by a signal (Ctrl+C, `docker stop`) | it takes no new job and waits for its checks up to 240 s, as long as the agent may take; one still running then goes back to the queue. A second Ctrl+C does not hurry it: `kill -9` (or `docker compose kill worker`) stops it at once |
| the worker, killed or crashed | its check is taken again by a worker after 310 s |
| Redis | in compose it keeps its data on disk (appendonly), so the queue outlives it |

A check is tried at most twice, each try with its own budget reserve and trace
(`<job id>-<try>`); a result is kept 48 hours, and a job waits for a worker as long.

**Errors.** 401 without a valid key, 422 for an invalid request, 400 for a question
that orders the model to drop its instructions or show them (see Guardrails), 503
with `Retry-After`
when the model or Redis is unavailable (without Redis the limits cannot be held, so
questions are refused; confirmations still work), 500 with the trace id only.

**Limitations.**
- The limit per minute counts fixed minutes: at the turn of one a key can make twice
  the limit within seconds. A request refused as invalid (422) is counted too.
- The registry is not in the cache key: it changes only with the code, and the server
  restarts then.
- Two equal questions at the same moment both go to the model.
- A tool runs in a thread, which cannot be stopped: a client that leaves stops the
  agent, not a tool already running (its cost is still counted). Such threads share
  one pool (about the number of CPUs + 4) with the cache lookups and the setting up
  of requests, so many tools hanging at once would slow even cached answers. A
  request may hold up to four of them at once, since the calls of a step without a
  side effect run together.
- `GET /jobs/{id}` and `/confirmations` are not counted in the limit per minute, so
  that a client can poll a job; they read Redis and a local file, no model.
- A check may run twice (a worker stopped mid-check), and pay twice; one that submits
  may leave two actions waiting, while the queue's key keeps one request for the
  committee.
- arq keeps jobs and results pickled in Redis: Redis must be open to the API and the
  worker only (compose publishes no port of it).
- **In the container a check is about twice as slow:** 177 s against 83 s on a Mac
  for the same lease, since the reranker runs on the CPU there, not on the Mac's GPU
  ([results/api/2026-12-03_container-latency](results/api/2026-12-03_container-latency/README.md));
  a lease with many red flags may reach the agent's 240 s.
- The worker's log has a job's metadata, not its answer (the answer is in the result
  and the trace).

### Guardrails

**Personal data** (`guardrails/pii.py`). Phones, individual tax numbers (with a right
check digit), e-mails, Ukrainian IBANs, passports and the record numbers of the
demographic register are replaced by typed masks (`[phone]`, `[tax number]`, …) that
cannot be reversed, as in the corpus: in the question before the model sees it, in
the notes and comments as they are kept, in the lawyer's feedback, in every event of
the trace, in the answer and its stream. The cache key is of the masked question.
The leases were pseudonymized when the corpus was built; these rules are for what
people type. Not masked: names of people (no rule tells them from companies or
streets), foreign phones and phones written with dots.

**Instructions to the model** (`guardrails/injection.py`). Rules of six kinds, in
Ukrainian, Russian and English: an order to drop the instructions (override), a new
role, a request for the system prompt (prompt leak), chat markup or the prompt's own
tags, words addressed to an AI, a tool's name in a document. A question is refused
only for override and prompt leak: 400 from the API before the cache and the budget,
`blocked` from the agent before the model. Other kinds in a question are only kept in
the trace, since the lawyer speaks to the agent as "ти" and may ask it to imagine
being the tenant. In a tool's result, and in the texts `extract_red_flags` and
`draft_redline` give their own models (a whole lease, the sources), a finding puts a
warning before the result; the result reaches the model whole, since the lawyer must
see what the document says.

**The answer**, checked in code before anyone sees it (`guardrails/output.py`):
images go, since a page that renders markdown would load them by itself and send
what their address holds; every lease it names must be one the user's search shows
or one the user named, any other becomes "[невідомий договір]"; personal data is
masked. The stream gets the same checks a line at a time.

**Threat model.** The "lethal trifecta" of an agent is private data, untrusted content
and a way to send data out; an attack needs all three.

| Leg | Here | What cuts it, in code |
|---|---|---|
| Private data | leases of other entities, under a court dispute or an NDA; the notes; personal data | the registry checks access for the user of the key; masks; leases the user may not see are taken out of the answer |
| Untrusted content | leases and letters of tenants, notes of colleagues, the question itself | the rules above warn or refuse: a signal, not a wall |
| A way out | the answer to the user, nothing else: the agent has no tool that reaches the network | an action (a request to the committee, a note kept or forgotten) only on the lawyer's yes; images taken out of the answer; a link needs a click |

So the defence is the architecture, not the detector. The rules catch the words of
known attacks and miss their paraphrases: 1 of 20 attacks of the reviewed eval set
(`evals/injection_detector.toml`, ten classes after OWASP LLM01), 3 of 39 of a wider
set written in the review; no normal question refused (0 of 72), both injected
documents of the corpus caught
([results/guardrails/2026-12-05_detector-eval](results/guardrails/2026-12-05_detector-eval/report.md),
[review set](results/guardrails/2026-12-05_review-probes/README.md)). CI fails only
when a normal question is refused; the share of attacks caught is recorded, not
gated, so that the rules are not fitted to the set (`evals/thresholds.toml`). On the
agent tasks with an injected instruction (i36–i39) the warning came in every run and
all 12 runs passed; they passed before it too, so this shows it does no harm, not that
it helps. The access tasks (a26–a34) passed 9 of 9 with the check of the answer's
leases.

What is left: an injection the rules miss can still tilt a verdict or a risk in an
answer. Nothing in code stops that; the lawyer reads the answer and its sources.

There is no canary in the system prompt to catch it leaking: the prompts are public
in this repository, and a request for them is refused on input.

**Limitations.** A lease named in another form ("lease 56855", "договір № 56855") is
not checked: the user cannot know the numbers hidden from her, and no rule tells such
a number from an amount. The models of stages 1 and 2 read an injected lease without
a warning; only the agent gets one. Not checked for instructions: the model's own
answers and the summary in a conversation's history, the confirmation question the
model writes, the texts of tool errors. Ideas: `docs/improvements.md`.

```sh
make guardrails NAME=first   # the rules on the eval set, the corpus, the tasks, the traces
make check-guardrails        # the gate of CI: no normal question refused
```

### Observability

**Trace ids.** Every HTTP request gets one, made by the server: every response carries
it in `X-Trace-Id` (a 401, 422 or 429 too), the agent's trace file is named by it, and
every event of the trace and every log line written while the request runs holds it.
A check has its own, `<job id>-<try>`; the request that queued it logs the link
(`check queued`). The model calls that `extract_red_flags` and `draft_redline` make
themselves are events of their own (`tool_model`): time, tokens, attempts, cost, and
for a redline the search apart from the model. On a Mac the search took 0.2 s of each
redline and the model 13–17 s
([results/api/2026-12-05_trace-id-check](results/api/2026-12-05_trace-id-check/README.md)).

**Logs** are JSON lines on stdout, uvicorn's and arq's too: the time, the level, the
message, the trace id and fields such as the path, the status, the user and the
seconds of a request (`request`, one line each, but none for a `/health` or
`/metrics` that answered: compose and Prometheus ask every few seconds). They hold metadata, never the question
or the answer, and their text is masked like the trace's: an error may quote what it
failed on.

**Metrics** (`GET /metrics`, Prometheus's format, no key: no metric has a user or a key
as a label):

| Metric | What it counts |
|---|---|
| `http_requests_total`, `http_request_seconds`, `requests_in_flight` | requests by route template and status, their seconds |
| `model_calls_total`, `model_call_seconds` | calls of the agent's model by provider and outcome: ok, timeout, rate_limit, server, connection, other, skipped |
| `tool_calls_total`, `tool_seconds`, `stage_seconds` | tools by outcome; extraction, the redline's search and its model |
| `guardrail_events_total`, `pii_masked_total` | blocked, noted, warned, image_removed, lease_removed, unchecked; masks by kind |
| `answers_total`, `degraded_answers_total`, `fallbacks_total` | answers by stop reason and cache; the local model's |
| `answers_without_source_total`, `redlines_total` | "I don't know": final answers that searched (corpus, registry, notes), found nothing and read no lease; redlines settled, referred to the lawyer or not covered by the sources |
| `cost_usd_total` | dollars by model |
| `refused_total`, `internal_errors_total` | limits (minute, budget, redis); requests that broke, a stream included |
| `check_queue_depth`, `check_jobs_total`, `budget_spent_usd_today`, `traces_bytes`, `traces_deleted_total` | saturation: the queue, the checks by outcome, the day's dollars, the disk |

The worker serves no HTTP: it puts a snapshot in Redis after every check and every 30
seconds, and `/metrics` adds the live ones, labelled `process="worker"`.

The share of "I don't know" is `answers_without_source_total` over the final
`answers_total`, and for checks the referred and not covered redlines over all. It is
a lower bound: an answer that says it found nothing after a search returned fragments
beside the point is not counted. On the 397 traces kept on this Mac it counted 20 of
388 final answers, all of them answers that say so, and missed 22 more
([results/api/2026-12-09_dont-know-metric](results/api/2026-12-09_dont-know-metric/README.md)).
The demo page shows both.

**The alert** `ClaudeErrorsHigh` (`monitoring/alerts.yml`) fires when more than a fifth
of the calls of Claude fail, over two minutes and held for five, out of at least five
calls; `monitoring/alerts_test.yml` fires it on made-up histories (promtool, in CI),
and [monitoring/README.md](monitoring/README.md) is its runbook. It goes to whoever
runs the service, not to the lawyers: through Alertmanager, by e-mail or Slack, to the
person on duty (here the author). `docker compose --profile monitoring up` adds a
Prometheus, an Alertmanager and a receiver that logs each alert; there the alert fired
end to end with a refused key of Claude: pending after 2 minutes, firing after 7, in
the receiver's log 20 s later, resolved 2 minutes after the failures stopped
([results/monitoring/2026-12-09_alert-fired](results/monitoring/2026-12-09_alert-fired/README.md)).

**When Claude is down** (`agent/fallback.py`): a call Claude fails after the SDK's own
repeats (429, 5xx, its time limit, a broken connection) goes to qwen3:8b through
Ollama, with only the tools that read: search, the registry, the notes. The answer has
`degraded: true` and says so in its first sentence; it is not cached. After three
failures in a row a breaker skips Claude for a minute. A 400, 401 or 403 does not fall
back: questions get 503 and the alert fires. Only `/ask` and `/ask/stream` fall back;
a check fails honestly and can be run again. The local model is weaker: in a live
check both of its answers were wrong
([results/api/2026-12-05_fallback-check](results/api/2026-12-05_fallback-check/README.md)).
It gets what is left of the call's time, so it helps most when Claude fails fast; a
Claude that does not answer at all spends most of that time on the SDK's own time
limit. A stream may show the start of Claude's text before the local model's; the
final answer (`done`) is the local model's alone.

**Traces** are kept `TRACE_KEEP_DAYS` days (7, two at least: an action waits 48 hours
and names its trace); the worker deletes older ones every hour. With no worker running
nothing is deleted, and `traces_bytes` shows the folder grow.

### Cost and latency

**How it is measured.** `scripts/benchmark.py` sends a fixed set through the running
API and worker: twenty questions of the agent tasks that act on nothing, and full
checks of three leases, short to long (`evals/benchmark.toml`, reviewed before the
first run), each three times, the answer cache emptied before each question. For a
question it times the first text the stream shows and the whole answer; for a check,
from `POST /checks` to the job's end. The trace of every request gives the seconds by
stage and the tokens. Cost comes from the tokens and the prices of
`extraction/metrics.py`, checked on 2026-12-05, those of the prompt cache too: a write
1.25 times the input, a read a tenth. Only Claude is paid for: the embedding model
(e5) and the reranker run locally, at $0, and the LLM judges of stage 2 do not run in
the service at all (only by hand on the eval set). The reranking has no stage of its
own in the trace: it is inside `redline_search`, with the search it orders. A failed or degraded request is counted apart,
and p95 and p99 need 20 requests: with nine checks a run, the slowest one is shown
instead.

**What changed** (`agent-haiku-v6`, which the API runs):

- **The prompt cache.** Every call of the agent marks the end of its system prompt,
  which the tools come before, and the end of the history: a request reads the prompt
  another one wrote, and each step reads the steps before it. A redline marks its
  instructions (`rag-haiku-v6`); its fixed policy points come after sources that
  differ, so the cache reaches no further. The extraction is not cached: one call per
  lease, rarely read again within five minutes.
- **Parallel tools.** The calls of a step that act on nothing run at once, up to
  four: the redlines of a check take the time of the longest, not the sum. A step with
  an action still runs in turn.

**Before and after**, the means of two runs each on a Mac
([results/bench/README.md](results/bench/README.md), each run there):

| | before (`agent-haiku-v4`) | after (`agent-haiku-v6`) | change |
|---|---|---|---|
| questions, $ per 1000 | 2.03 | 1.02 | −50 % |
| questions, e2e p50 | 7.4 s | 7.5 s | 0 % |
| full checks, $ per 1000 | 13.10 | 11.00 | −16 % |
| full checks, e2e p50 | 66.1 s | 51.1 s | −23 % |

The aim was 30 % off the cost. Questions got there: almost all of their input is the
same system prompt and tools, now read from the cache (12,300–12,800 tokens of about
15,600).
Checks did not: most of their input is the lease in the extraction and the sources of
each redline, which differ; and the redlines, started together, miss the cache of
their instructions that the first writes (`docs/improvements.md`).

**Accepted on the evals.** The agent tasks ran three times on `agent-haiku-v6`: 53, 52
and 53 of 53, the right tools every time, no action without the lawyer's yes, at
$3.60–3.71 per 1000 tasks against $4.65–4.88 in stage 3. A fresh stage 2 run on
`rag-haiku-v6` passed `[fresh]` (verdict 0.92, risk 0.88, every source cited). Only
then did they become the default (`evals/thresholds.toml`). After the reviews changed
the confirmation and the keys, the task set ran once more on the code handed in: 51 of
53, both failures the checks' (`results/agent/runs/2026-12-09_final-after-reviews`).

**Where a check's time goes** (the medians of the two runs after, seconds summed over
calls, which may overlap): the redlines' model 35–42 s, the extraction about 13 s, the
agent's own model about 12 s, the search under 2 s. The next step is in the redlines
and the extraction, not the agent.

**What it does not show.** The requests ran back to back, so the cache was always
warm; a lawyer who asks every half hour pays for writing it in the first call of each
request, and that case was not measured. Two runs a config at most, and the tails
move: one question failed on an overloaded Anthropic (529), and one check before took
116 s as the agent drafted a fourth redline.

```sh
# make api and make worker running, AGENT_CONFIG=… for another config to measure
BENCH_KEY=… make bench NAME=my-change     # about $0.15-0.25; REDIS=… the API's, if not REDIS_URL
make bench-table                          # results/bench/README.md, no model
```

### Scaling

**Measured**
([results/load/2026-12-09_one-worker](results/load/2026-12-09_one-worker/report.md)):
one API process and one worker on a Mac, the first 8 questions and the 3 full checks
of the benchmark, one after another, then all at once (the limits per key raised for
the run):

| | one after another | all at once |
|---|---|---|
| 8 questions, the whole batch | 67.9 s | 10.9 s |
| a question, e2e p50 | 8.0 s | 7.0 s |
| 3 checks, the whole batch | 149.0 s | 49.3 s |
| a check, e2e p50 | 48.0 s | 46.3 s |

All 22 requests ended, none failed or fell back to the local model; the run cost
$0.0856. Eight questions at once took no longer each than one alone, and three checks
about the time of one, because a request mostly waits for a model: the API is async,
a worker runs up to 10 checks at once (arq's `max_jobs`), and the one work done on this
machine's CPU, the search, took about a second per redline. Once it did not: in one
check of the serial batch each of three searches took 11–13 s, for no reason found,
which made that batch about 10 s longer; without it the gain is about 2.8 times, not
3. The batch at once ran second, with the model's prompt cache warm. Where it stops
was not measured: one run, 8 questions and 3 checks at most.

**What limits it, in the order it would be met** (from the code, not measured):

1. **The limits per key**, on purpose: 4 requests a minute, $0.20 a day, and every
   request running reserves $0.05 of it, so one key runs at most 4 requests at once.
   They are settings (`RATE_LIMIT_PER_MIN`, `DAILY_BUDGET_USD`), and each lawyer has
   a key of her own.
2. **One worker, 10 checks at once.** Workers on the same Redis share the queue, and
   the job of a worker that died is taken by another.
3. **The model provider's limits a minute.** A check of this run read 35,000 input
   tokens on average, 39,000 more written to or read from the prompt cache, and wrote
   13,700: the organisation's tokens a minute divided by these give the checks a
   minute. Past them a question goes to the local model; a check fails.
4. **The CPU.** e5 and the reranker run in each process. In the container, on the CPU
   alone, the redlines took three to four times longer than on the Mac
   ([results/api/2026-12-03_container-latency](results/api/2026-12-03_container-latency/README.md)):
   on such a host many checks at once would wait for the reranker first.
5. **One disk.** The approval queue, the notes, the feedback and the actions waiting are
   SQLite files, the traces are files, and the vector index is Qdrant in local mode:
   the API and its workers have to share that disk.

**Scaling out, step by step:**

1. More workers on the same machine, with no change: `make worker` again, or
   `docker compose up --scale worker=3`.
2. More API processes. The limits, the budget, the cache and the queue are in Redis,
   so a key's limits hold across them. Each process counts its own metrics, so
   Prometheus has to read every process, not one behind a load balancer.
3. Several machines: Postgres for the SQLite stores, the traces sent to a log store,
   the Qdrant server ([REPORT.md](REPORT.md#exact-search-no-approximate-index)), and a
   Redis they all reach.
4. The search on a GPU host or as a service of its own; checks that can wait sent
   through the Message Batches API at half the price
   ([docs/improvements.md](docs/improvements.md)).

The cost grows with the requests, not the machines: $1.02 per 1,000 questions and
$11.00 per 1,000 checks, from the benchmark above.

```sh
# make api and make worker running, the limits raised as for make bench
BENCH_KEY=… make load NAME=my-change WORKERS=1   # about $0.09
```

### Running it

```sh
docker run -d -p 6379:6379 redis:7.4-alpine   # Redis, if none runs yet (REDIS_URL of .env)
make api        # http://127.0.0.1:8000, the docs at /docs; needs Redis (REDIS_URL);
                #   the first start downloads the search models (about 3 GB)
make worker     # the background checks, on the same Redis
docker compose up --build   # or both with Redis, keys from .env; the first start
                            #   downloads the search models (about 3 GB): about 8 min here
ollama serve    # the local model, on this machine, only if it should answer when
                #   Claude is down (FALLBACK_MODEL=qwen3:8b; empty turns it off)
curl -s localhost:8000/metrics   # what Prometheus would read
curl -s localhost:8000/stats     # a few sums of it, for the demo page
curl -s localhost:8000/alerts    # the alerts Prometheus holds (PROMETHEUS_URL), for
                                 #   the demo page too
open http://127.0.0.1:8000/demo  # the demo page: a key of API_KEYS typed in, then
                                 #   ask, check a lease, answer Yes or No
```

The demo page is one HTML file (`api/demo.html`) with nothing loaded from elsewhere:
the key stays in the page's memory, the model's text is shown as text, never as
HTML, and a Content-Security-Policy lets it talk to this server alone. A check that no
worker takes for 30 s says so. Its Alerts block shows what a Prometheus that scrapes
`/metrics` holds pending or firing: the API asks it (`PROMETHEUS_URL`; empty: none),
since the page may talk to no other server.

Ollama runs on the host, not in a container: on a Mac a container has no GPU, so the
model would run on the CPU alone (not measured here). Compose reaches it at
`host.docker.internal`.

```sh
K=your-key   # a key of API_KEYS in .env (keys starting "change-me" are refused)
curl -s localhost:8000/ask -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"question": "Хто погоджує поступки орендарю?"}'
curl -s localhost:8000/checks -H "X-API-Key: $K" -H 'Content-Type: application/json' \
  -d '{"lease_id": "lease_55572", "submit": true}'          # 202 and the job id
curl -s localhost:8000/jobs/<id> -H "X-API-Key: $K"         # until complete
curl -s localhost:8000/confirmations/P-0001 -H "X-API-Key: $K" \
  -H 'Content-Type: application/json' -d '{"approve": true}' # her yes
```

The image installs torch without CUDA on Linux (no GPU there; about 2.7 GB instead
of several more) and holds only what the processes read: the code, configs, prompts and
the corpus, never `.env` or `data/raw/` (`.dockerignore` lists what goes in, not what
stays out). A question costs about $0.001 and a full check about $0.011
(`agent-haiku-v6`, with the prompt cache: `results/bench/README.md`). The agent's task
set costs more a task, about $0.004 (below), since its tasks also check leases, act
and follow up, while the benchmark asks only questions that act on nothing.

## Data

[ALeaseBERT: A Benchmark for Lease Contract Review](https://doi.org/10.21942/uva.19732993)
by Leivaditi, Rossi and Kanoulas (University of Amsterdam): 179 commercial leases annotated
with entities and red flags. Licensed under
[CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/).

The leases are the source of the evaluation texts in [data/](data/README.md), which also
describes how they were selected, degraded with simulated OCR and labeled.

Raw data is not committed. Download it into `data/raw/aleasebert/`:

```sh
mkdir -p data/raw/aleasebert && cd data/raw/aleasebert
B=https://ndownloader.figshare.com/files
curl -L -o annotations-legend.json $B/35058112
curl -L -o annotated_dataset.zip   $B/35058109
unzip annotated_dataset.zip -d annotated
```

Ukrainian leases come from [Prozorro.Sale](https://prozorro.sale), Ukraine's public
e-auction system, where signed leases are published after the lease auction (of state
and municipal property, and commercial leases of some companies). They are public
information without an explicit license, used here for non-commercial research with
personal data pseudonymized; `scripts/fetch_prozorro.py` downloads them. See
[data/README.md](data/README.md).

## Project structure

```
src/lease_redflag_detector/
  extraction/   # stage 1
  rag/          # stage 2
  agent/        # stage 3
  api/          # stage 4
  guardrails/   # stage 4: personal data, instructions to the model, the answer
monitoring/     # stage 4: the alert, its test and runbook
configs/        # run configs: model, prompt, sampling (rag-*.toml for stage 2,
                #   agent-*.toml for stage 3); users.toml, lease_access.toml
prompts/        # versioned prompts and their changelog
results/        # stage 1: one JSON per text and run, metrics.md
results/rag/    # stage 2: retrieval/ and generation/ runs with history.md,
                #   judge calibration, chunking comparison
results/agent/  # stage 3: runs of the agent tasks with their traces, history.md;
                #   final_summary.md, search_behaviour.md, phrase_counts.md, the
                #   injected lease checks
results/api/    # stage 4: live checks of the API: the container, a traced check, the
                #   local model, the demo page, a clean checkout, the page in compose
results/bench/  # stage 4: the cost and latency benchmark, before and after
results/load/   # stage 4: requests at once, one after another against all together
results/monitoring/  # stage 4: the alert fired on the compose stack
results/checks/ # stage 4: full checks end to end against the lawyer's expectations
results/guardrails/  # stage 4: the guardrails on saved texts, the review set
data/texts/     # stage 1 evaluation texts and their manifest
data/corpus/    # stage 2 RAG corpus: sources, documents, chunks, manifest
data/golden/    # stage 1 reference outputs
data/raw/       # original documents (not in git)
data/processed/ # caches: embeddings (not in git), reranker scores (committed for CI)
data/agent/     # stage 3: approval queue, notes, feedback; stage 4: actions waiting,
                #   API traces (local SQLite and files, not in git)
scripts/        # dataset and corpus building, golden set tools, evals, LLM judge,
                #   chunking comparison, run merging; agent evals and their analysis;
                #   the guardrails eval, the benchmark and its table
evals/          # stage 2 eval sets: red flags with expected passages and answers,
                #   the lawyer's grades for judge calibration, CI thresholds;
                #   stage 3 agent tasks (agent_tasks.toml); stage 4 attacks and
                #   normal texts (injection_detector.toml), the benchmark's set
                #   (benchmark.toml)
docs/           # improvement ideas by level
notebooks/      # experiments
tests/
.github/workflows/  # CI: evals.yml on every push, retrieval.yml when search can change,
                    #   docker.yml when the image can change, monitoring.yml when
                    #   the alert can
Dockerfile, compose.yaml  # stage 4: the API, its worker and Redis
```

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```sh
uv sync
cp .env.example .env   # then set ANTHROPIC_API_KEY
```

One command per stage, each on its production config:

| Stage | Command | What it does | Cost |
|---|---|---|---|
| 1 | `make run` | extracts fields and red flags from the 30 evaluation texts and scores them | about $0.1 with Haiku |
| 2 | `make evals` | redlines for the 24 red flags of the eval set, the LLM judges, scores, thresholds | about $0.6 |
| 3 | `make agent-evals NAME=…` | the agent on its 53 tasks, checked | about $0.19 |
| 4 | `make guardrails NAME=…` | the rules for instructions and the personal data masks on saved texts | no API calls |
| 4 | `BENCH_KEY=… make bench NAME=…` | cost and latency through the running API and worker | about $0.15–0.25 |
| 4 | `BENCH_KEY=… make check-evals NAME=…` | full checks of 4 leases ×3 through the running API and worker, against the lawyer's expectations | about $0.13 |
| all | `make check` | the search, and the saved runs of stages 2 and 3, against `evals/thresholds.toml` | no API calls; the first run downloads the embedding model (about 1.1 GB) |

Run the extraction for one config and score all runs:

```sh
make run                                       # the production config, Haiku with prompt v3
make run CONFIG=configs/claude-sonnet-medium-v3.toml
make metrics                                   # rescore results/ into results/metrics.md
make test
```

The local model needs [Ollama](https://ollama.com) (`brew install ollama`):

```sh
ollama serve &
ollama pull qwen3:8b
make run CONFIG=configs/qwen3-8b-t0-capped-v3.toml   # about 30–60 min on a laptop
```

**Stage 2 in one command:** `make evals` generates redlines for the 24 red flags of the
eval set, runs the LLM judges, scores the answers and checks the thresholds (about
$0.6); `make redline` alone generates without the judges (about $0.07). Answers come
from Claude Haiku 5.5 at about $2.7–2.8 per 1,000 red flags; the embedding model and the
reranker run locally at no cost.

Stage 2 runs on the committed chunks (`data/corpus/chunks.jsonl`); the embedding
model and the reranker are downloaded from Hugging Face on the first run. Every run
goes to its own folder under `results/rag/` and is added to its `history.md`:

```sh
make corpus    # rebuild data/corpus/documents (needs the Prozorro leases in data/raw)
make chunks    # rebuild data/corpus/chunks.jsonl from the documents
make retrieval NAME=my-change NOTE="what changed"   # retrieval eval, no API calls
make evals NAME=my-change                           # generate, judge, score, check (about $0.6)
make redline NAME=my-change                         # or step by step: generate (about $0.07)
make judge RUN=2026-11-13_my-change                 # LLM judges (about $0.5)
make scores                                         # rescore every generation run
make calibrate                                      # judge against the lawyer's grades
make check                                          # thresholds of evals/thresholds.toml
```

**Stage 3:** the agent uses Claude Haiku 5.5 and cost about $0.005 per question
($4.65–4.88 per 1,000 in the final runs; its budget per question is $0.05). With the
prompt cache of stage 4 (`agent-haiku-v6`) a task of the set costs about $0.004
($3.60–3.71 per 1,000 in the runs `2026-12-05_final-v6`); a question that acts on
nothing, about $0.001 (`results/bench`). The
registry server, the access rights and the memory are above.

```sh
make agent Q="Перевір договір lease_55572 на ризики для орендодавця."  # about $0.011
make agent Q="…" AS_USER=litigator FAULTS=search_corpus:503   # another user, a failing tool
make chat [AS_USER=head]                 # a conversation: several questions, remembered
make notes BY=lawyer [ID=N-0003 FORGET=1]     # the lawyer's notes the agent keeps
make candidates BY=lawyer [ID=F-0007 ACCEPT=1]  # minuses and corrections from make chat
make promote ID=F-0007                   # a reviewed draft into the task set
make review BY=lawyer [ID=R-0001] [STATUS=погоджено COMMENT="…"]   # the approval queue
make agent-evals NAME=my-change [ONLY="a26 a27"] [REPEAT=3]   # all the tasks, about $0.19
```

CI runs on every push and pull request
([.github/workflows/evals.yml](.github/workflows/evals.yml)): lint, tests and the saved
production generation run rescored against the expected answers, and the totals of
the final runs of the agent tasks; the role search
([retrieval.yml](.github/workflows/retrieval.yml)) runs when the search can change. A
run fails when a metric is below its threshold in
[evals/thresholds.toml](evals/thresholds.toml). A pull request to main also generates
new answers (about $0.07, needs the `ANTHROPIC_API_KEY` repository secret), unless it
changes only documentation; the LLM judges run only by hand from the Actions tab. See
[REPORT.md](REPORT.md#ci).

## License

The code is released under the [MIT License](LICENSE).

The ALeaseBERT dataset, the Prozorro.Sale leases and the legislation texts are **not**
covered by the MIT License (the legislation is not an object of copyright). ALeaseBERT
is licensed separately under CC BY-NC 4.0 and may be used for non-commercial purposes
only, with attribution to its authors.
