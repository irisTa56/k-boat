"""A model that answers as a test says, for tests of what is asked of one."""

from typing import Any

from kboat.model_call import RunOutput


class FakeRunner:
    """Answers each call in turn: a dict is the structured answer, a string an error."""

    def __init__(self, *answers: dict[str, Any] | str) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []

    def run(self, **kw: Any) -> RunOutput:
        self.calls.append(kw)
        got = self.answers.pop(0)
        n = f"s-{len(self.calls)}"
        if isinstance(got, str):
            return RunOutput(None, n, 0.01, got)
        return RunOutput(got, n, 0.01, None)
