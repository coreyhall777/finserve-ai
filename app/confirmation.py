"""Recognise an unambiguous confirmation or cancellation of the pending proposal.

The decision on a write is recorded by the application, never inferred from model output.
Only short whole replies count ("yes", "go ahead, please", "no, cancel it"). Anything more
("yes, but the October one") is left to the model, which asks again or prepares a new
proposal, as the design requires when the target changes or the answer is unclear.
"""

from __future__ import annotations

import re
from typing import Literal

Decision = Literal["confirm", "cancel"]

CONFIRM = {
    "yes", "yeah", "yep", "yup", "sure", "confirm", "confirmed", "i confirm",
    "go ahead", "go for it", "do it", "do", "proceed",
    "file it", "submit it", "raise it", "confirm it",
    "file the dispute", "submit the dispute", "raise the dispute", "confirm the dispute",
    "yes go ahead", "yes do it", "yes confirm", "yes i confirm", "yes proceed", "yes do",
    "yes file it", "yes submit it", "yes raise it", "yes confirm it",
    "yes file the dispute", "yes submit the dispute", "yes raise the dispute",
}
CANCEL = {
    "no", "nope", "cancel", "cancel it", "cancel the dispute", "cancel that",
    "don't", "do not", "don't do it", "do not do it", "don't file it", "do not file it",
    "don't submit it", "do not submit it", "never mind", "nevermind", "forget it",
    "no cancel", "no cancel it", "no don't", "no don't file it", "no do not file it",
    "no never mind", "no forget it", "no thanks",
}
_LEADING = {"ok", "okay", "alright", "right", "um", "uh", "hmm", "so", "well"}
_TRAILING = {"thanks", "now", "then"}
_SYNONYMS = {"yeah": "yes", "yep": "yes", "yup": "yes", "nope": "no", "nevermind": "never mind"}


def _normalise(text: str) -> list[str]:
    text = text.lower().replace("’", "'").replace("‘", "'")
    text = re.sub(r"[^a-z' ]+", " ", text)
    words = [_SYNONYMS.get(w, w) for w in text.split() if w and w != "please"]
    # Collapse repeats ("yes yes") and strip filler at either end.
    collapsed: list[str] = []
    for w in words:
        if not collapsed or collapsed[-1] != w:
            collapsed.append(w)
    while collapsed and collapsed[0] in _LEADING:
        collapsed.pop(0)
    while collapsed:
        if collapsed[-2:] == ["thank", "you"]:
            del collapsed[-2:]
        elif collapsed[-1] in _TRAILING:
            collapsed.pop()
        else:
            break
    return collapsed


def classify(text: str) -> Decision | None:
    """'confirm', 'cancel', or None when the reply is not an unambiguous decision."""
    words = _normalise(text)
    if not words or len(words) > 6:
        return None
    phrase = " ".join(words)
    if phrase in CONFIRM:
        return "confirm"
    if phrase in CANCEL:
        return "cancel"
    return None
