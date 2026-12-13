from __future__ import annotations

import pytest

from app.confirmation import classify


@pytest.mark.parametrize("text", [
    "Yes", "yes.", "Yes, please.", "Yeah, go ahead", "OK, go ahead.", "okay confirm",
    "Yes please go ahead", "file it", "Confirm.",
    "Yes, file the dispute", "yes yes", "Sure, thanks", "Yes, do it", "Please confirm",
])
def test_unambiguous_confirmations(text):
    assert classify(text) == "confirm"


@pytest.mark.parametrize("text", [
    "No", "No, cancel it.", "Cancel", "Don’t file it", "Never mind", "no thanks", "Forget it",
])
def test_unambiguous_cancellations(text):
    assert classify(text) == "cancel"


@pytest.mark.parametrize("text", [
    "", "Yes, but dispute the October one instead",
    "What is the bounce charge?", "ok", "okay", "Stop", "No, the October one",
    "yes I want to know my EMI", "Maybe", "I'm not sure",
    "yes go ahead and also check my last payment for the other loan",
])
def test_anything_else_is_left_to_the_model(text):
    assert classify(text) is None
