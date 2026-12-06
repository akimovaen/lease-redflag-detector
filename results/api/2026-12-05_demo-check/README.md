# The demo page, clicked through

`GET /demo` on 2026-12-05 (stage 4, PR 5, step 1), through `make api` and `make worker`
on an Apple Silicon Mac (Redis db 15, `agent-haiku-v6`, no fallback), in headless
Chrome driven over its debug protocol: the key typed into the page, the buttons
clicked, the page's text read back. Four requests, $0.0255 in all.

| What was clicked | What the page showed | Seconds | $ |
|---|---|---|---|
| Ask: «Хто погоджує поступки орендарю?» | the text as it streamed, the tools (`search_corpus` ×2), then the final answer and its line (final, 2 steps, trace id) | 15.5 | 0.0018 |
| Check lease_55572, also submit | the job queued, in progress with its seconds, complete; the answer: a request (R-0002) already waits, none made | 44.7 | 0.0128 |
| Check lease_75286, also submit | complete; the answer: no point needs the committee, nothing submitted | 47.1 | 0.0106 |
| Ask to keep a note, then No on its card | a card «P-0003 · remember» with Yes and No; No gave `declined`, and Refresh then showed nothing waiting | 3.0 | 0.0003 |

The panel of `/stats` counted along: 1 question, 2 checks complete, 11 model calls
ok, none failed, $0.0253 before the note. Neither check left an action to confirm:
the queue already held a request for lease_55572, and lease_75286 has no point the
committee approves. So the Yes and No buttons were tried on a note, which waits for
the lawyer's yes the same way. A Yes was not clicked, to leave the queue and the
notes as they were.

After the review the page was loaded again, with its Content-Security-Policy (only
its own inline script and styles, requests to the same server alone), and the API
running with no worker: the panel of `/stats` filled, so the script and its requests
passed the policy, and a check left queued showed after 32 s "No worker has taken it
yet: is make worker running?". No model was called.
