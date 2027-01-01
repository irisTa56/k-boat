"""A clock a test moves by hand, patched in by the ``clock`` fixture."""


class Clock:
    """The wall clock, standing still but for what a test moves it on by."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def advance(self, *, hours: float) -> None:
        self.now += hours * 3600
