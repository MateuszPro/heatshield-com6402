"""Emergency-language indicators for support request descriptions (US10c).

A description that matches any of these English word patterns is flagged so that
a member of staff reads it urgently. Groups 1-5 follow the NHS signs of
heatstroke (NHS, 2026); groups 6-7 are general emergency wording proposed by the
team. A flag is a prompt for a person, not a diagnosis, and no flag does not mean
no emergency. The check never uses the AI, so it works when the AI is off.

Matching ignores letter case and spacing, treats straight and curly apostrophes
the same, and uses whole words, so "999" inside a longer number does not match.
"""

import re

# Group name -> phrases. The order of the groups is the order they are reported.
GROUPS = {
    "unresponsive": (
        "not responding", "unresponsive", "unconscious", "passed out", "collapsed",
        "won't wake up",
    ),
    # A bare "fit" is left out on purpose: "fit and well" would match.
    "seizure": ("seizure", "having a fit", "fitting", "convulsing"),
    "breathing": (
        "can't breathe", "cannot breathe", "struggling to breathe", "short of breath",
        "breathing very fast",
    ),
    "confusion": ("confused", "disorientated", "not making sense", "slurred speech"),
    "heatstroke": (
        "heatstroke", "heat stroke", "not sweating", "stopped sweating",
        "very high temperature",
    ),
    "chest_pain": ("chest pain", "pain in my chest"),
    "explicit_emergency": ("emergency", "ambulance", "999", "dying"),
}

_APOSTROPHES = str.maketrans({"‘": "'", "’": "'"})


def _pattern(phrase):
    words = (re.escape(word) for word in phrase.split())
    return re.compile(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)")


_PATTERNS = {
    group: tuple(_pattern(phrase) for phrase in phrases)
    for group, phrases in GROUPS.items()
}


def matched_groups(text):
    """Names of the groups the text matches, each once, in the fixed order."""
    if not text:
        return []
    normalised = text.translate(_APOSTROPHES).casefold()
    return [
        group for group, patterns in _PATTERNS.items()
        if any(pattern.search(normalised) for pattern in patterns)
    ]
