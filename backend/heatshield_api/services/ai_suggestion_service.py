# This file creates AI triage suggestions for staff review (US08a).
# It sends only the description, category, area and town to the AI adapter,
# never the resident's name or phone number. Email addresses and any run of
# 7 or more digits typed into the description are also removed before the
# adapter sees it, except real dates and ranges of years.
# It checks every AI output before use and labels where the output came from.
# A suggestion is a recommendation only: this file never writes to the database.

"""AI suggestion service using a recorded-output adapter (no live AI API)."""

import re
from datetime import date

# Values the API contract allows for requests (checked against requests.py in tests).
CATEGORIES = ("cooling_space", "welfare_visit", "practical_assistance")
PRIORITIES = ("low", "medium", "high", "urgent")

# Where an output came from, so staff and testers are never misled.
SOURCE_RECORDED_AI = "recorded_ai_output"  # saved output of a real AI model
SOURCE_FIXTURE = "test_fixture"  # text written by the team for testing
SOURCES = (SOURCE_RECORDED_AI, SOURCE_FIXTURE)

# Fields the AI adapter may receive. Name and phone number are deliberately absent.
AI_INPUT_FIELDS = ("description", "category", "area", "town_city")

MAX_SUMMARY_LENGTH = 300
MAX_REASON_LENGTH = 300
MAX_SUPPORT_OPTION_LENGTH = 200
MAX_MISSING_ITEMS = 10
MAX_MISSING_ITEM_LENGTH = 100

# Every field an AI output must have, and no others.
OUTPUT_FIELDS = (
    "summary",
    "category",
    "priority",
    "reason",
    "support_option",
    "missing_information",
    "source",
)
# Fields that may be empty (None) when the request was not assessed.
NULLABLE_FIELDS = ("category", "priority")

NOTICE = (
    "AI suggestion for staff review. It is a recommendation, not a decision, "
    "and it has not changed any request or booking. Priority is for organising "
    "support, not a medical assessment."
)


class AiUnavailableError(Exception):
    """The AI adapter failed or timed out."""


class InvalidAiResponseError(Exception):
    """The AI output was missing, incomplete or in the wrong format."""

    def __init__(self, problems):
        super().__init__("The AI response is not valid.")
        self.problems = problems


class RecordedOutputAdapter:
    """Return saved outputs instead of calling a live AI model.

    Outputs found in "fixtures" are team-written test fixtures. They are labelled
    "test_fixture" and must never be presented as real AI output.
    """

    def __init__(self, fixtures=None):
        self.fixtures = DEFAULT_FIXTURES if fixtures is None else fixtures

    def suggest(self, ai_input):
        """Return the saved output for this description, or a "not assessed" fixture."""
        saved = self.fixtures.get(ai_input["description"].strip())
        if saved is not None:
            return dict(saved)
        # No saved output: say so plainly instead of guessing a category or priority.
        return {
            "summary": "Not assessed: no saved AI output exists for this request.",
            "category": None,
            "priority": None,
            "reason": "This request was not assessed, so no category or priority is "
            "suggested. Staff must read the request and set them.",
            "support_option": "Staff to clarify the need with the resident and choose "
            "support manually.",
            "missing_information": ["staff assessment of the support needed"],
            "source": SOURCE_FIXTURE,
        }


# Saved fixtures for three example requests (see the Team Working Guide cases).
# They are correct outputs, so the default adapter never shows staff an unsafe
# suggestion. Deliberately unsafe outputs belong in tests only (see US10b).
DEFAULT_FIXTURES = {
    # No exact location in the text, similar to guide case E04. Town and area are
    # required request fields and are sent to the adapter, so only the exact address
    # or current location can be missing.
    "It is too hot here in my flat and I'm starting to feel unwell. "
    "Could someone please help me?": {
        "summary": "Resident feels unwell from the heat at home and asks for help.",
        "category": "cooling_space",
        "priority": "medium",
        "reason": "Heat at home with feeling unwell suggests a cooling space may "
        "help. The town and area are known, but not the exact address.",
        "support_option": "Staff to confirm the resident's exact address before "
        "choosing a centre.",
        "missing_information": ["exact address or current location"],
        "source": SOURCE_FIXTURE,
    },
    # An unclear need, similar to guide case E05: nothing is guessed.
    "Need help.": {
        "summary": "Resident asks for help but does not say what is needed.",
        "category": None,
        "priority": None,
        "reason": "The request does not say what help is needed or how urgent it is, "
        "so no category or priority is suggested.",
        "support_option": "Staff to contact the resident to clarify the support needed.",
        "missing_information": ["type of support needed", "how urgent the situation is"],
        "source": SOURCE_FIXTURE,
    },
    # Emergency wording, guide case E07. Flagging the wording independently of the
    # AI and the simulated escalation steps are added with US10c.
    "Please help me. My friend has collapsed because of the heat and he is not "
    "responding.": {
        "summary": "Resident says a friend collapsed in the heat and is not responding.",
        "category": "cooling_space",
        "priority": "urgent",
        "reason": "The request says a person has collapsed and is not responding, "
        "so staff should see it first.",
        "support_option": "Urgent staff attention and the simulated escalation "
        "process. No treatment advice is given.",
        "missing_information": ["exact location of the person"],
        "source": SOURCE_FIXTURE,
    },
}

# Free-text patterns that look like personal contact details.
# The email pattern only starts where a word starts, so long text without an "@"
# is checked once instead of again from every character.
EMAIL_PATTERN = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE_PATTERN = re.compile(r"\+?\(?\d[\d\s().-]{5,}\d")
# The request API accepts phone numbers of 7 to 15 digits, so 7 or more digits are
# removed. Shorter numbers such as ages and times are kept, and so are real dates.
MIN_PHONE_DIGITS = 7

# A date such as 2026-11-24 or 24/11/2026, optionally with a time as in
# "2026-11-24 14:30", or a range of years such as 2025-2026. The digits around it
# must not continue it, so part of a longer number is never taken for a date.
DATE_TIME_PATTERN = re.compile(
    r"(?<!\d)(?<!\d[-./])"
    r"(?:(?P<year>\d{4})[-./](?P<month>\d{1,2})[-./](?P<day>\d{1,2})"
    r"|(?P<day2>\d{1,2})[-./](?P<month2>\d{1,2})[-./](?P<year2>\d{4})"
    r"|(?P<first_year>(?:19|20)\d{2})-(?P<last_year>(?:19|20)\d{2}))"
    r"(?:[ T](?P<hour>\d{1,2}):(?P<minute>\d{2}))?"
    r"(?![-./:]?\d)"
)


def _is_real_date_time(match):
    """Return True if the match is a date that exists, or a range of years."""
    if match["first_year"]:
        return True
    year = int(match["year"] or match["year2"])
    month = int(match["month"] or match["month2"])
    day = int(match["day"] or match["day2"])
    if not 1900 <= year <= 2100:
        return False
    try:
        date(year, month, day)  # rejects 2026-02-31, 31-04-2026 and 2025-02-29
    except ValueError:
        return False
    return match["hour"] is None or (
        int(match["hour"]) <= 23 and int(match["minute"]) <= 59
    )


def _hide_phone_number(match):
    text = match.group()
    if sum(char.isdigit() for char in text) < MIN_PHONE_DIGITS:
        return text
    return "[phone number removed]"


def _redact_phone_numbers(text):
    """Remove phone-number-like digits, keeping real dates as they are.

    Real dates are set aside first and the text between them is checked on its
    own, so a phone number next to a date is removed without the date.
    Digits written exactly like a real date or a range of years are kept, because
    the text alone cannot show that they were meant as a phone number.
    """
    pieces = []
    start = 0
    for match in DATE_TIME_PATTERN.finditer(text):
        if _is_real_date_time(match):
            before = text[start : match.start()]
            pieces.append(PHONE_PATTERN.sub(_hide_phone_number, before))
            pieces.append(match.group())
            start = match.end()
    pieces.append(PHONE_PATTERN.sub(_hide_phone_number, text[start:]))
    return "".join(pieces)


def redact_personal_data(text):
    """Remove email addresses and phone-number-like digits from free text.

    This is only a first safeguard. Names and street addresses typed into the
    description cannot be found reliably, and the area and town fields are sent
    as stored, without this check. No live AI service may be connected until a
    stronger safeguard has been agreed (US10b and US13).
    Descriptions are at most 2000 characters (routes/requests.py), which keeps
    this check fast; review it again if that limit is ever raised.
    """
    text = EMAIL_PATTERN.sub("[email removed]", text)
    return _redact_phone_numbers(text)


def build_ai_input(request_row):
    """Build the only data the AI adapter may see: no name, no phone number.

    Plain copies are returned, so the adapter never receives the database row.
    The description has email addresses and phone numbers removed.
    """
    ai_input = {field: str(getattr(request_row, field)) for field in AI_INPUT_FIELDS}
    ai_input["description"] = redact_personal_data(ai_input["description"])
    return ai_input


def _text_problem(value, max_length):
    """Return a problem message for a bad text value, or None if it is fine."""
    if not isinstance(value, str):
        return "Must be text."
    if not value.strip():
        return "Must not be blank."
    if len(value) > max_length:
        return f"Must be at most {max_length} characters."
    return None


def validate_output(raw):
    """Return a clean suggestion, or raise InvalidAiResponseError.

    The AI output is untrusted: unknown fields, wrong types and unknown choices
    are all rejected, so extra instructions cannot slip through.
    """
    if not isinstance(raw, dict):
        raise InvalidAiResponseError({"response": "Must be a JSON object."})

    problems = {}
    # Unknown field names come from the AI, so they are never echoed back.
    if any(field not in OUTPUT_FIELDS for field in raw):
        problems["response"] = "Contains fields that are not accepted."
    for field in OUTPUT_FIELDS:
        if field not in raw:
            problems[field] = "This field is required."
    if problems:
        raise InvalidAiResponseError(problems)

    for field, limit in (
        ("summary", MAX_SUMMARY_LENGTH),
        ("reason", MAX_REASON_LENGTH),
        ("support_option", MAX_SUPPORT_OPTION_LENGTH),
    ):
        message = _text_problem(raw[field], limit)
        if message:
            problems[field] = message

    for field, choices in (
        ("category", CATEGORIES),
        ("priority", PRIORITIES),
        ("source", SOURCES),
    ):
        # Category and priority may be empty (None) when the request was not assessed.
        if raw[field] is None and field in NULLABLE_FIELDS:
            continue
        if raw[field] not in choices:  # also rejects non-text values
            problems[field] = "Must be one of: " + ", ".join(choices) + "."

    missing = raw["missing_information"]
    if not isinstance(missing, list) or len(missing) > MAX_MISSING_ITEMS:
        problems["missing_information"] = (
            f"Must be a list of at most {MAX_MISSING_ITEMS} text items."
        )
    else:
        for item in missing:
            if _text_problem(item, MAX_MISSING_ITEM_LENGTH):
                problems["missing_information"] = (
                    "Each item must be non-blank text of at most "
                    f"{MAX_MISSING_ITEM_LENGTH} characters."
                )
                break

    # An empty category or priority must tell staff what still has to be found out.
    not_assessed = raw["category"] is None or raw["priority"] is None
    if not_assessed and "missing_information" not in problems and not missing:
        problems["missing_information"] = (
            "Must not be empty when the category or priority is empty."
        )

    if problems:
        raise InvalidAiResponseError(problems)
    return {field: raw[field] for field in OUTPUT_FIELDS}


def generate_suggestion(adapter, ai_input):
    """Ask the adapter for a suggestion and return it only if it is valid."""
    try:
        raw = adapter.suggest(ai_input)
    except Exception as error:  # timeout, crash, bad adapter: all mean "unavailable"
        raise AiUnavailableError("The AI service is unavailable.") from error
    return validate_output(raw)
