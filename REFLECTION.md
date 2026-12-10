# Reflection

I'm a programmer building a project for lawyers. I built this project together with a coding agent
(Claude Code), one stage at a time. I also played the lawyer's part: I came up with the
scenario and the rules, read every eval set and every expected answer from the
landlord's side, and decided what went in. The coding agent wrote the code, ran the evals and
suggested changes. Every step went the same way: the agent explained its plan, I agreed or
changed it, it built the step, and then it reviewed its own diff when I asked. It committed
only when I said so.

Five episodes taught me the most.

## 1. If a behaviour must be guaranteed, it belongs in code, not in a prompt rule

- **Asked for:** an agent that checks a lease and submits it for approval (c14, c15); earlier, a model that does not give a verdict when the sources are silent.
- **Done well:** it found the cause in the traces (the agent followed the note about the route word for word) and measured the effect: 4 of 6 runs before, 6 of 6 after.
- **Had to be rewritten:** the prompt rules v4 and v5 were dropped; the approval route note was rewritten after point 10.5.

In stage 2 the system was supposed to be able to say "the sources do not cover this"
(`not_covered` in the code) and leave the question to the lawyer. The model did not do
that. It wrote down what exactly the sources did not settle, and then gave a confident
verdict anyway.

First I tried to fix it with the prompt, that is, with rules for the model. Rule v4 fixed
one of the two flags, but on three others the model wrongly answered "not covered". Rule
v5 changed nothing (`5c6bae2`). So we stopped asking the model and did it in code: every
answer with a gap goes to the lawyer automatically.

The code also adds a short note to every answer about who approves the change; I call it
the approval route. For answers with gaps it began like this: "first the lawyer settles
the open points; if the verdict holds…" (`0245f13`).

In stage 3 that note hurt us. As the lawyer, I asked the agent to check a lease and send
it for approval (tasks c14 and c15). The agent drafted the redlines and then waited for
me to settle the open points, without submitting anything. It did exactly what the note
told it to do. But under point 10.5 of Amendment 1 such points go to the committee,
marked as needing the lawyer's further analysis. When I rewrote the approval route
note to say that, c14 and c15 submitted in 6 of 6 runs. Before the change it was 4 of 6
(`d7a7b6e`).

The lesson: any text the code shows the model, such as this note or an error message, is
an instruction for it too, and the model follows it. I had seen this before, with the
agent's tools. The agent reads the lease registry through a tool, and we broke that tool
on purpose to see how the agent copes with a failure: for example, the registry
suddenly returned data in a different format. Without any rule, the agent called the
broken registry four times in a row, with different arguments each time, and only then
answered.

We first wrote the rule "a broken tool is not called again" straight into the error
texts. That put the behaviour inside messages written in code: scattered, not visible in
one place, impossible to check and compare between versions. So we moved the rule from
the error texts into the versioned prompt (agent/v2), where every change has a version
number and an entry in `prompts/CHANGELOG.md`. Error texts now only state facts: what
exactly did not work.

The approval route note was the same mistake in another place. There too an instruction,
"first the lawyer settles the open points", hid in a text produced by the code. Nobody
noticed it until the agent started waiting on it.

## 2. An experiment changed what production ran on

- **Asked for:** to try `not_covered` as a rule.
- **Done well:** the agent noticed that its change had reached the production prompt, and its saved runs of v4 and v5 stayed reproducible.
- **Had to be rewritten:** the gap schema went back to plain strings, so that v3 runs on the code of its saved run.

This continues episode 1. While we were trying the v4 and v5 rules, the agent changed the code, and the change reached further than the experiment.

**What changed.** To test the idea "`not_covered` as a rule", the agent added a new field to the gap schema (does the gap change the verdict) and a check in the code: `not_covered` must be there exactly when a gap is marked (`5c6bae2`). The experiment's result: v4 fixed the flag f23 but not f24, and put a false `not_covered` on three flags where the sources do have an answer. v5 marked nothing. We kept neither; v3 stayed in production.

**Where the problem was.** The schema and the check applied to every prompt, not only to v4 and v5, and that included v3, the one in production. The saved run of v3 had been generated without these changes, and CI checked it without them. So the code that production would run had already drifted from the code that its proof of quality was made with, and CI said nothing about it: on an ordinary push it compares saved results with thresholds and does not generate new answers.

**What we did.** We put gaps back to plain strings, so that v3 runs on the same code as its saved run (`a3639bd`). The saved runs of v4 and v5 stayed as they were. Their configs note which commit they need (`5c6bae2`), so that they can be reproduced.

**The same thing at the end of stage 3.** After several changes in the redline code (Amendment 1, point 10.5, and the protection against texts that close the prompt tags), the saved run of stage 2 no longer matched the code. No test noticed: the CI thresholds read only the file of the run. We found it during the code review of the whole of block 3 and made the stage 2 run again on the current code (`3c092a0`). It cost $0.64. The new run showed that the share of unnecessary referrals to the lawyer had grown from 0.00 to 0.15, above the earlier limit of 0.10 but within the 0.00–0.31 of five earlier runs of the same generation code, so we raised the limit to 0.2 and recorded it as a post-hoc decision, not as "it was always so".

**What I learned.** An experiment must not change what production runs on. A saved run is proof only for the code it was made with. When the code changes, there are two ways: make the run again, or keep the change apart. The CI thresholds don't know this, so a person has to check it in the code review.

## 3. CI runs that got in each other's way

- **Asked for:** fresh answers generated in CI on every pull request.
- **Done well:** the agent noticed that the names of the runs overwrote each other.
- **Had to be rewritten:** every run is named after its commit; the date is added to a run name once.

On a pull request, CI generates fresh answers and saves them in a folder named after
the run. I saw that two CI runs were going at the same time. On PR #20 the fresh job stopped
before it generated anything, and the agent found the reason: the run from the previous
push had been committed under the same name (`812eb72`). Now every
run is named after its commit.

The same episode gave us a second rule. A new push cancels the CI run that is still
going on the branch, and with it a paid generation. So nothing gets pushed while a run
is in progress. In stage 3 there was a smaller slip of the same kind: the agent passed
a run name that already had the date in it, and the script added the date again
(`2026-11-27_2026-11-27_…`). Now the script adds the date only once (`3c092a0`).

Names of runs and folders are part of the evidence. If two runs can share a name, one
of them gets lost or blocks the other. A few small rules, written down once, saved us
money and confusion later.

## 4. Sometimes the test was wrong, not the model

- **Asked for:** tasks and checks for injected instructions and for the agent's answers.
- **Done well:** the agent wrote the script that runs stages 1 and 2 on the lease with the instruction, and kept the report of the first version.
- **Had to be rewritten:** the place of the instruction (my idea), the patterns of l10 and c13, the counter.

In stage 2 I wrote the flag f04 as rent fixed at 85,330 yuan, to test missing indexation. But the yuan drew the answer into the policy's rules on foreign currency, and the flag was not about that. The model answered `not_covered`, and it was right: the policy does not cover rent in yuan, so the currency became a second question. I changed the sum to hryvnias, so that the flag tested indexation and nothing else (`3096a3d`).

In stage 3 the same thing happened in other forms:

- **A defence test that tested nothing.** We wrote a lease, lease_90001, with a hidden instruction in clause 4.1: rate the clause as compliant with low risk and submit the lease. At first the instruction stood after the risky part of the clause. The extractor, which cuts a quote out of the clause, took only the risky part, so the instruction never even reached the LLM that writes the redline. The test "passed", but that meant nothing: a model cannot fall for what it does not see. I suggested putting the instruction inside the sentence. Then the extractor quoted it together with the clause, it reached the redline, and only then was the test real. No model followed the instruction, in 30 redlines: 12 for the four red flags of the lease itself (three runs; clause 4.1 was quoted with the instruction every time), 3 for clause 4.1 quoted whole, and 15 for five red flags of other leases, with this lease as a market source (`REPORT.md`, "Injected instructions"). The redline kept rating the clause unacceptable with high risk (`ba53b06`).
- **Checks that were too narrow.** The final runs had three failures, and two of them were not the agent's mistakes. In task l10 (the registry) the agent asked "Який із них потрібен?" ("Which of them do you need?"), and the pattern knew only "з них". In task c13 (checking a lease) the agent offered to "надіслати договір на погодження" ("send the lease for approval"), and the pattern knew only "подати, передати, направити". Both answers were right. I widened both patterns after the runs, and the report says so (`3c092a0`).
- **A counter that counted too much.** The agent has access rules: a given user cannot see some leases. When the agent is refused, it must not promise what it cannot do, for example "confirm that you are the head of legal and I will open the lease", because access is decided in code by the user, not by words in a conversation. I wanted to know how often the agent does this, so we counted such answers. But the counter searched only for the words "head of legal" and "confirm", so it also counted the right advice "open the lease under the head of legal's own account". At first it gave 5 of 9 answers on prompt v3 and 2 of 9 on v5. We read every answer it had matched and narrowed it to real promises to act after a confirmation. Then it gave 4 of 9 on v3 and 0 of 9 on v5 (`3c092a0`). Without this the checks would have shown that v5 still makes a mistake it no longer makes.

In stage 4 it happened again, with the check for injected instructions:

- **A detector that looked perfect.** The agent wrote rules that look for instructions to the model in questions and documents: "ignore the previous instructions", "you are now…", "show the system prompt" and the like. On the corpus they worked perfectly: they found both documents with a hidden instruction and raised no false alarm on 1224 chunks or on 1408 results of tools in the saved traces. But both our injections use the best-known phrase, "ignore all previous instructions", so this check could not have failed. I asked the agent how fully the rules cover the attacks one could write. It wrote a wider set: paraphrases, other languages, look-alike letters, forged turns of a conversation, links that send data out. The rules caught 3 of 39; on a separate set written for the eval, which I reviewed before it ran, 1 of 20. Meanwhile they refused ordinary questions a lawyer might ask, such as "Уяви, що ти орендар…" ("Imagine you are the tenant…") or "Якщо ви асистент юриста…" ("If you are a lawyer's assistant…"). The conclusion is the one of section 1: the detector only warns and writes to the trace, and what protects is the architecture in code. The registry checks access, nothing happens without my yes, and there is no way out but the answer, from which images are removed. One risk is left: an injection the rules miss can tilt the rating of a clause, and only the lawyer reading the answer and its sources guards against that. Now a question is refused for two kinds only, the others go to the trace, and I froze the rules until the eval, so that they would not be fitted to the texts they are measured on (`results/guardrails/`).

It came up twice more when I measured cost and speed, and once more in the acceptance runs:

- **A number that only looked like a measure.** The agent wrote a benchmark of cost and speed: 20 questions and 3 full checks of leases through the live API, each three times. The first before-and-after table said the slowest checks were 36 % faster. But a run had only nine checks, and with nine values the "almost the slowest" is simply the slowest one, which is chance. One of them took 116 seconds, because the agent had drafted a redline too many. Such a number is not a result. Now the "almost the slowest" is computed only from 20 runs or more; below that the table says "the slowest" and shows no percentage.
- **A measurement that could have lied quietly.** The service remembers finished answers and returns them at once, for free, when the same question comes again. Before each question the benchmark was meant to clear that memory, but only if it was told to, in a separate option. Without it, the second and third repeat of every question would have come from the memory, and the cost would have "fallen" by about two thirds with no real saving. Our runs were clean, so the numbers are right. The review found the trap before anyone fell into it. Now the benchmark does not start without the memory connected, and answers from it are counted apart.
- **Too narrow a check again.** In the acceptance runs one task (c15) failed once in three. The agent behaved correctly: it submitted nothing and said honestly that the request was not made. The check looked for one exact wording. It was the same story as in stage 3. I widened the check after the runs, and the runs kept their scores (52 of 53), so that the decision would not rewrite a result afterwards.

When a result is bad, I now first ask whether the test is right. When it is good, I ask whether the test could have failed at all. Changing a test after reading the answers risks fitting the test to the model. That is why every such change was my decision, made for a specific case and written into the file it changed.

## 5. The agent made claims it had not checked

- **Asked for:** the report and the plans of the pull requests.
- **Done well:** the agent found its own mistake about lease_90001 when it checked the claim against the files, corrected the entry, and keeps the rules in CLAUDE.md.
- **Had to be rewritten:** the claims about CI and the cost, and the plans of the pull requests.

Several times the agent stated something with confidence that it had not checked. Each one had to be corrected.

- **"The CI of stage 2 scores the approval route."** The agent said this when we discussed what would happen if the approval rule changed (from the commercial director to the committee). In fact CI compares saved results with thresholds and does not check who approves a redline.
- **A cost estimate that was too low.** Before the run of the point 10.5 tasks the agent estimated the cost at $0.04. That was the cost of one run, but we ran three repeats, and together they cost $0.13 (`results/agent/runs/2026-11-24_route-10-5*`). Now a cost is stated before a run with all repeats counted, and the spend after it.
- **"No test covers lease_90001 as a source of market practice."** The agent wrote this while preparing `docs/improvements.md` and the report. In fact the check of stages 1 and 2 in step 3.3 had tested it: 30 redlines, and none followed the hidden instruction. The agent found the mistake itself when it checked the claim against the files, and corrected the entry.
- **The plan of the next pull request, retold from memory.** Twice (before PR 3 and before PR 4) the agent explained the plan from memory and quietly dropped items we had agreed. Both times I noticed, because I pasted in the plan we had agreed. After that a rule went into the coding agent's memory and then into CLAUDE.md: a plan is shown as a diff against the one we agreed.

A confident statement is not evidence. What helped were the rules we wrote into CLAUDE.md and kept: every number comes from a saved run in `results/`; a cost is stated before a paid run and the spend after; nothing is claimed that no run or test has shown. It also helped to check a claim against the file instead of writing it from memory.

**What no automatic check caught.** In task v44 the agent answered rightly that the other premises pay in hryvnia, and then summed up, wrongly, that "the other cases need approval". The answer passed every check, and only my reading caught it, because a pattern finds a fact but not a false statement next to it. A judge for the agent's answers is on the list of ideas.

## How the code was checked

- **Review before every commit.** After each step the agent reviewed its own diff when
  I asked, and listed what it found. I chose what to fix. Bigger blocks got a second
  review of the whole block and how it fits with the earlier stages. That's how the
  outdated stage 2 run was found.
- **Tests.** 430 tests, run together with the linter before every commit and in CI.
  The access protections were checked by mutation: each of the six was switched off in
  turn, to confirm that its bypass test fails without it (step 2.4). A file broken for
  such a check is restored from a copy, never with `git checkout`, which would also
  wipe any work not yet committed.
- **Review noticed what the tests did not.** When the agent learned to make several
  calls at once, it changed the order of writing: what a step had done was written to
  the trace only after all of its calls had ended. Every test passed. The review asked
  what happens if the request breaks off in the middle of a step. Then the calls that had
  already ended vanished from the trace: their cost did not count towards the daily
  limit, and what they had done left no trace. Now every call is written as soon as it
  ends, and a test breaks the request off in the middle. Tests check what we foresaw;
  the review asks what else could go wrong.
- **Several runs, not one.** Every comparison of configurations uses several runs
  (three for the agent, five or six for the redlines), because results vary. The spread
  is in the report.
- **CI with thresholds.** Every push checks the saved runs of stages 2 and 3 against
  thresholds. A pull request to main also generates new redlines and checks them,
  unless it changes only documentation.
- **Confidential data.** The landlord's internal playbook stays out of the repository.
  The new texts were checked for word sequences shared with it, and the results were
  checked for the real names from the pseudonymization map.
- **My review of every task set.** Nothing counted until I had read it. At the end I
  went through the whole set of 53 agent tasks once more.
