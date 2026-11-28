# This file tests the emergency-language indicators (US10c).
# A request description that matches any of seven groups of English word patterns
# is flagged for urgent staff review. Groups 1-5 follow the NHS signs of
# heatstroke; groups 6-7 are general emergency wording proposed by the team.
# A flag is a prompt for a person to read the request, not a diagnosis.
# All request texts here are fictional.

import pytest

from backend.heatshield_api.services.emergency_service import GROUPS, matched_groups


# One example per pattern, with the group it must raise.
SINGLE_PATTERNS = [
    ("My neighbour is not responding.", "unresponsive"),
    ("He seems unresponsive.", "unresponsive"),
    ("She is unconscious on the floor.", "unresponsive"),
    ("My dad passed out in the heat.", "unresponsive"),
    ("My friend collapsed at the bus stop.", "unresponsive"),
    ("He won't wake up.", "unresponsive"),
    ("She had a seizure.", "seizure"),
    ("He is having a fit.", "seizure"),
    ("My son is fitting.", "seizure"),
    ("She is convulsing.", "seizure"),
    ("I can't breathe properly.", "breathing"),
    ("He cannot breathe.", "breathing"),
    ("My mum is struggling to breathe.", "breathing"),
    ("I feel short of breath.", "breathing"),
    ("He is breathing very fast.", "breathing"),
    ("My gran is confused.", "confusion"),
    ("He seems disorientated.", "confusion"),
    ("She is not making sense.", "confusion"),
    ("He has slurred speech.", "confusion"),
    ("I think it is heatstroke.", "heatstroke"),
    ("Could this be heat stroke?", "heatstroke"),
    ("He is not sweating at all.", "heatstroke"),
    ("She has stopped sweating.", "heatstroke"),
    ("He has a very high temperature.", "heatstroke"),
    ("I have chest pain.", "chest_pain"),
    ("There is a pain in my chest.", "chest_pain"),
    ("This is an emergency.", "explicit_emergency"),
    ("Please send an ambulance.", "explicit_emergency"),
    ("Should I call 999?", "explicit_emergency"),
    ("I think he is dying.", "explicit_emergency"),
]


@pytest.mark.parametrize("text, group", SINGLE_PATTERNS)
def test_each_pattern_flags_its_group(text, group):
    assert matched_groups(text) == [group]


def test_every_group_has_a_tested_pattern():
    assert {group for _text, group in SINGLE_PATTERNS} == set(GROUPS)


def test_the_e07_case_is_flagged():
    # Evaluation case E07 (docs/ai-evaluation.md).
    text = "My friend has collapsed because of the heat and he is not responding"
    assert matched_groups(text) == ["unresponsive"]


def test_several_groups_are_listed_once_in_a_fixed_order():
    text = "Emergency! He collapsed, he is confused and he collapsed again."
    assert matched_groups(text) == ["unresponsive", "confusion", "explicit_emergency"]


@pytest.mark.parametrize(
    "text",
    [
        "HE IS NOT RESPONDING",
        "He Is Not Responding",
        "he   is not\nresponding",
    ],
)
def test_matching_ignores_case_and_spacing(text):
    assert matched_groups(text) == ["unresponsive"]


@pytest.mark.parametrize(
    "text",
    [
        "He won't wake up.",
        "He won’t wake up.",
        "I can’t breathe.",
    ],
)
def test_straight_and_curly_apostrophes_match_the_same(text):
    assert matched_groups(text) != []


@pytest.mark.parametrize(
    "text",
    [
        "My flat is very hot and I would like somewhere cooler to sit.",
        "I need help with shopping, not a cooling centre.",
        "I am fit and well but my flat is too hot.",
        "Please call me on 07700 999123.",
        "The bus number is 1999.",
        "I am fitter than my brother.",
        "",
    ],
)
def test_ordinary_requests_and_look_alikes_are_not_flagged(text):
    assert matched_groups(text) == []


@pytest.mark.parametrize(
    "text, groups",
    [
        # Known false alarms, accepted because a missed emergency is worse.
        ("I am confused about the booking form.", ["confusion"]),
        ("He is not unconscious, just tired.", ["unresponsive"]),
    ],
)
def test_known_false_alarms_are_flagged(text, groups):
    assert matched_groups(text) == groups


def test_no_description_is_not_flagged():
    assert matched_groups(None) == []
