# The same check on a Mac and in the container

The traces of one full check of `lease_55572` by the lawyer ("Перевір договір
lease_55572 на ризики для орендодавця."), run through `POST /checks` and the worker
on 2026-12-03, stage 4, PR 1, step 5:

- `mac.jsonl`: `make api` and `make worker` on an Apple Silicon Mac, where torch runs
  the search models on the GPU (MPS);
- `container.jsonl`: `docker compose up` in OrbStack on the same Mac, a Linux
  container with torch on the CPU (10 CPUs); the second try of the job, after the
  first was cut by a restart of the worker.

| Step | Mac | Container |
|---|---|---|
| `extract_red_flags` | 13.1 s | 13.5 s |
| `draft_redline` ×3 | 19.4 / 22.3 / 15.4 s | 16.0 / 72.5 / 62.1 s |
| the whole check | 83.3 s, $0.0154 | 177.4 s, $0.0141 |

The model calls take the same time in both; the redlines, which search the corpus
and rerank it, take three to four times longer in the container: the reranker
(`BAAI/bge-reranker-v2-m3`) runs on the CPU there. One run on each side, so a
direction, not a measurement; see `docs/improvements.md`.
