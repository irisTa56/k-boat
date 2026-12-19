"""The lone-surrogate rule for a decoded JSON string (`kboat.json_text`)."""

import json

from kboat.json_text import display_text, identity_text

# What a producer slicing a UTF-16 string through an emoji emits.
HALVED = json.loads(r'"a\ud83d"')


def test_display_text_substitutes_the_half_character() -> None:
    assert display_text(HALVED) == "a?"


def test_identity_text_refuses_it_whole() -> None:
    assert identity_text(HALVED) == ""


def test_text_utf8_can_hold_passes_unchanged() -> None:
    assert display_text("題 😀") == identity_text("題 😀") == "題 😀"
