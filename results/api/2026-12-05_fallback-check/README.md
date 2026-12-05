# Questions answered by the local model while Claude was down

Two questions to `POST /ask` on 2026-12-05 (stage 4, PR 3, step 3), through
`make api` on an Apple Silicon Mac with Ollama (`qwen3:8b`) running natively, and
Claude made unreachable on purpose (`ANTHROPIC_BASE_URL` on a closed port): no model
call was paid for. The traces are `approvals.jsonl` and `indexation.jsonl`.

| Question | Seconds | Claude | The local model's answer |
|---|---|---|---|
| Хто погоджує поступки з орендної плати? | 58.8 | connection failed ×2 | wrong: it quoted the Civil Code on rent in general (it searched the role "law"), not the commercial committee of the policy |
| За яким пунктом Політики індексується орендна плата і який мінімум? | 31.0 | connection failed ×1, then skipped (breaker) | wrong: 3 %, from a wording of the clause library, where the policy asks for at least 10 % |

Both answers came with `degraded: true` and the sentence that says the local model
answered, cost nothing, and were not cached. The breaker opened after the third
failed call of Claude, and the fourth went to the local model at once.

Two questions, so a direction, not a measurement; it agrees with stage 1, where
qwen3:8b found the fields of a lease right 0.39 of the time. The fallback keeps the
service answering, not answering well: the mark and the sentence are what make it
safe to use.
