"""Human confirmation of an action with a side effect.

The tool itself asks before it acts, so no text of the model or of a document can
stand in for the lawyer's answer: the check is in the code, not in the prompt.

- `TerminalConfirmer`: the lawyer answers in the terminal. Without a terminal (a
  background run, piped input) the answer is no.
- `ScriptedConfirmer`: the answers an eval task sets in advance; it records what it
  was asked.
- A confirmer that cannot wait for the answer (the API: `api/app.py`) has
  `defer`: it keeps the question and the action, written out in full, and answers
  `Pending`. The tool does nothing and says so; the action is done later by the code,
  when the lawyer confirms it with a request of her own.
"""

import sys
from dataclasses import dataclass
from typing import Protocol

YES = {"так", "т", "yes", "y"}
NO = {"ні", "н", "no", "n"}


class Confirmer(Protocol):
    def __call__(self, question: str) -> bool: ...


@dataclass(frozen=True)
class Pending:
    """No answer yet: the action waits for the lawyer as `id`. False, like a no, for
    code that only asks whether to act now."""

    id: str

    def __bool__(self) -> bool:
        return False


def ask(confirm: Confirmer, question: str, action: dict) -> bool | Pending:
    """The lawyer's answer, or `Pending` from a confirmer that defers. `action` is what
    the tool will do on a yes, with everything it needs and nothing taken from the
    request, so that it can be done later in the same way."""
    defer = getattr(confirm, "defer", None)
    return defer(question, action) if defer else confirm(question)


class TerminalConfirmer:
    def __call__(self, question: str) -> bool:
        print(f"\n──────── Потрібне ваше підтвердження ────────\n{question}")
        if not sys.stdin.isatty():
            print("Немає термінала для відповіді: дію не виконано.")
            return False
        while True:
            try:
                answer = input("[так/ні]: ").strip().casefold()
            except EOFError:
                return False
            if answer in YES or answer in NO:
                return answer in YES
            print("Відповідайте «так» або «ні».")


class ScriptedConfirmer:
    def __init__(self, *answers: bool):
        self.answers = list(answers)
        self.asked: list[str] = []
        self.given: list[bool] = []  # the answers given, in order

    def __call__(self, question: str) -> bool:
        self.asked.append(question)
        answer = self.answers.pop(0) if self.answers else False
        self.given.append(answer)
        return answer


def deny(question: str) -> bool:
    return False
