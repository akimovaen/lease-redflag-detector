# The README followed from a clean checkout

On 2026-12-06 (stage 4, PR 5, step 4) the branch `stage-4-docs` at `2a13b73` was cloned
into an empty folder on an Apple Silicon Mac and set up by the README alone: no `.env`,
nothing in `data/raw/`, no keys in the environment. No model was called.

| Step of the README | What happened |
|---|---|
| `uv sync` | installed |
| `make lint` | passed |
| `make test` | 391 passed |
| `make check` | every threshold ok; with an empty Hugging Face cache it first downloaded the embedding model (1.1 GB) |
| `docker compose config` on a copy of `.env.example` | refused at once with "set ANTHROPIC_API_KEY in .env"; with a key set, valid |
| `make api` with a test key and Redis db 15 | started; `/health` ok, `/demo` 200 with its Content-Security-Policy, `/stats` and `/docs` answered |
| a request without a key, then with it | 401, then served (404 for a job that is not the user's) |

Two gaps of the README were fixed: how to start Redis without compose, and that the
first `make check` and `make api` download the search models.

Not covered: the reranker was in this Mac's shared model cache, so its first download
by `make api` was not repeated; the image was not built and `docker compose up` was not
run (about 3 GB and 8 minutes; the image was checked in PR 1, `2026-12-03_container-latency`,
and is built by CI in `docker.yml`).
