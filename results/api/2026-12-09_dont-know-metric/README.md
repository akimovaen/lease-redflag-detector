# The "I don't know" metric on saved traces

On 2026-12-09, after a review asked for the share of "I don't know" answers among the
metrics, `answers_without_source_total` and `redlines_total` were added to
`api/metrics.py`. Before they counted, the new `TraceMetrics` was run over the traces
this Mac had kept (`data/agent/traces/`, not in the repository): 397 traces of the API,
the benchmark, the load test and the demo, from 2026-12-02 to 2026-12-09. No model was
called: $0.

**What counts.** A final answer that searched (the corpus with `search_corpus`, the
registry with `find_leases`, the notes with `recall_notes`), found nothing, and read no
lease or source (`get_lease`, `read_lease_section`, `extract_red_flags`,
`draft_redline`). A redline by its outcome: settled by the sources, referred to the
lawyer (`needs_decision`), or `not_covered`. The numbers below are of that code, the
code under review: a first version without the reads and the notes counted the same.

| | count |
|---|---|
| final answers | 388 |
| answers without a source | 20 (5.2 %) |
| redlines settled / referred / not covered | 76 / 53 / 2 |

**Does it count the right answers?** The final answers were also searched for words
that say nothing was found ("не знайдено", "не містить правил", "не регулює", "не
відповідає на це питання" and the like, in the first 400 characters): 42 answers.

- All 20 counted are among them: each says the policy has no rule on the question
  (keeping animals, 5) or the registry has no lease of that name (15).
- 22 are not counted: the agent searched and the search returned fragments beside the
  point (a minimum insurance sum the policy does not set), or it said so without a
  search of its own.

So the metric is a lower bound of "I don't know": it never counted an answer that
gave one, and it missed about half of those that said they had none. The word search
is a check made for this note, not a metric: its words were written by looking at
these answers.
