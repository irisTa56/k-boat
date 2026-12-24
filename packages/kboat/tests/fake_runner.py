"""A model that answers as a test says, for tests of what is asked of one."""

from typing import Any

from kboat.model_call import Conversation, RunOutput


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
            return RunOutput(None, n, 0.01, got, "model-1")
        return RunOutput(got, n, 0.01, None, "model-1")


class FakeTalker(FakeRunner):
    """Answers each turn of its conversations in turn, as `FakeRunner` does each call.

    A turn is on record as a call, with the number of the `conversation` it is part of.
    """

    def __init__(self, *answers: dict[str, Any] | str) -> None:
        super().__init__(*answers)
        self.conversations = 0

    def converse(self, *, system_prompt: str, schema: dict[str, Any]) -> Conversation:
        self.conversations += 1
        opened = {
            "conversation": self.conversations,
            "system_prompt": system_prompt,
            "schema": schema,
        }
        return _FakeConversation(self, opened)


class _FakeConversation:
    def __init__(self, talker: FakeTalker, opened: dict[str, Any]) -> None:
        self._talker = talker
        self._opened = opened
        self._ended = False

    def say(self, prompt: str) -> RunOutput:
        assert not self._ended, "said after an error, which ends the conversation"
        out = self._talker.run(prompt=prompt, **self._opened)
        self._ended = out.error is not None
        return out
