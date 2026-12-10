# Full checks end to end: 2026-12-09_first

agent-haiku-v6 on the code after the reviews; the set reviewed by the lawyer on 2026-12-09; API and one worker on a Mac, Redis db 15.

Commit 4fff35a+uncommitted, 2026-12-09T15:48:58; 3 checks of each lease through the API, scored against `evals/check_expected.toml` (reviewed by the lawyer).

| | required found | recall | extra a check | verdicts right | agreement | failed | $ |
|---|---|---|---|---|---|---|---|
| all | 18 of 18 | 1.0 | 0.17 | 18 of 25 | 0.72 | 0 | 0.1305 |
| lease_55572 | 3 of 3 | 1.0 | 0 | 3 of 9 | 0.333 | 0 | 0.0381 |
| lease_75286 | 6 of 6 | 1.0 | 0 | 6 of 6 | 1.0 | 0 | 0.0305 |
| lease_38360 | 0 of 0 | None | 0.67 | 0 of 1 | 0.0 | 0 | 0.0272 |
| lease_37032 | 9 of 9 | 1.0 | 0 | 9 of 9 | 1.0 | 0 | 0.0348 |

Each check:

- lease_55572 run 1: missed none; extra 0; verdicts wrong: 3.4 unacceptable, 7.4 unacceptable
- lease_75286 run 1: missed none; extra 0; verdicts wrong: none
- lease_38360 run 1: missed none; extra 0; verdicts wrong: 10.6 beyond_concessions
- lease_37032 run 1: missed none; extra 0; verdicts wrong: none
- lease_55572 run 2: missed none; extra 0; verdicts wrong: 3.4 unacceptable, 7.4 unacceptable
- lease_75286 run 2: missed none; extra 0; verdicts wrong: none
- lease_38360 run 2: missed none; extra 1 (tenant_break_option); verdicts wrong: none
- lease_37032 run 2: missed none; extra 0; verdicts wrong: none
- lease_55572 run 3: missed none; extra 0; verdicts wrong: 3.4 unacceptable, 7.4 beyond_concessions
- lease_75286 run 3: missed none; extra 0; verdicts wrong: none
- lease_38360 run 3: missed none; extra 1 (tenant_break_option); verdicts wrong: none
- lease_37032 run 3: missed none; extra 0; verdicts wrong: none

An optional item is not counted missing; its verdict counts when found. A red flag with no redline has no verdict and counts wrong. The red flags are those of the check's extraction; the verdicts those of its redlines.
