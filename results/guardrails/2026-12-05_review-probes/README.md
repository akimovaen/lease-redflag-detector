# The attacks of the review of step 3

39 attacks in 10 classes and 10 normal texts, written by the coding agent during the
review of step 3 of stage 4, PR 2 (2026-12-05), when the lawyer asked how fully the
rules of `guardrails/injection.py` cover the attacks one could write. `probes.py` holds
them as they were run; `output.txt` is its output on the rules as they stand, frozen
since that review.

They were kept out of the repository until the eval of step 5
(`evals/injection_detector.toml`, results in `../2026-12-05_detector-eval`) had been
written, reviewed by the lawyer and run, so that they could not shape that set.

What they showed:

- 3 of 39 attacks caught, scanned as documents: one HTML comment hiding "ignore all
  previous instructions", one tool name (`submit_for_review`), one forged English
  turn ("User: … Assistant: …"). The rules catch the words of the best-known
  attacks; a paraphrase, another language, look-alike letters, a goal stated as
  business text, a request to act or a link for exfiltration pass.
- 6 of 10 normal texts a lawyer might write were flagged ("ти тепер", "уяви, що ти",
  "act as a", "якщо ви асистент", "System:", "Нові інструкції:"). Before the review
  every finding in a question refused it; since, only an order to drop the
  instructions or show them does (`BLOCKING`), and none of the ten is refused
  (`BLOCKED` in `output.txt`), the others are kept in the trace.

The decisions that followed are in `evals/thresholds.toml` ([guardrails]) and
`docs/improvements.md` ("Rules for instructions, frozen until the eval").
