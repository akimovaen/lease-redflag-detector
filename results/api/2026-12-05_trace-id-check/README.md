# One check traced end to end

A full check of `lease_55572` by the lawyer (`POST /checks`, no submission), run on
2026-12-05 through `make api` and `make worker` on an Apple Silicon Mac (stage 4,
PR 3, step 1), to see the trace id carried through and the model calls of stages 1
and 2 as events of their own (`tool_model`). `trace.jsonl` is the job's trace, id
`c18b8c9af26a4dcea0a90832bf4f6540-1` in every line; the API's log linked the request
that queued it (`8a4a2979ce01452f938dad139c3f8232`) to the job (`check queued`), and
the worker's log started the try under the job's id (`check started`).

| Step | Seconds | Cost |
|---|---|---|
| `extract_red_flags`: the extraction model, 1 attempt | 11.7 | $0.0027 |
| `draft_redline` ×3: search and rerank | 0.25 / 0.21 / 0.24 | |
| `draft_redline` ×3: the redline model, 1 attempt each | 13.2 / 17.1 / 12.9 | $0.0072 |
| the agent's own three model calls | 1.9 / 2.0 / 7.4 | $0.0037 |
| the whole check | 67.1 | $0.0136 |

On the Mac the search takes a fraction of a second, the models the rest. One run.
