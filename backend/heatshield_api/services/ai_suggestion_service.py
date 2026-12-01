# This file creates AI triage suggestions for staff review (US08a).
# It sends only the description, category, area and town to the AI adapter,
# never the resident's name or phone number. Email addresses and any run of
# 7 or more digits typed into the description are also removed before the
# adapter sees it, except real dates and ranges of years.
# It checks every AI output before use and labels where the output came from.
# An output that contains contact details is discarded (US10b). Medical or
# treatment advice, and claims that something was already approved or booked,
# are flagged for staff review in safety_flags (US10b).
# A suggestion is a recommendation only: this file never writes to the database.

"""AI suggestion service using a recorded-output adapter (no live AI API)."""

import re
from datetime import date

# Shared runtime choices; AI output validation still enforces its own contract.
from ..request_values import CATEGORIES, PRIORITIES
from ..validation import unicode_text_problem

# Where an output came from, so staff and testers are never misled.
SOURCE_RECORDED_AI = "recorded_ai_output"  # output of a real AI model (saved or live)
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
    as stored, without this check, so the optional live mode (US13) is for
    fictional data only.
    Descriptions are at most 2000 characters (request_validation.py), which keeps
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
    return unicode_text_problem(value)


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

    # Contact details in the output could belong to anyone, so the whole output is
    # discarded rather than saved and shown to staff (US10b). Real dates are kept.
    for field in ("summary", "reason", "support_option"):
        text = raw[field]
        if field not in problems and isinstance(text, str) and _has_contact_details(text):
            problems[field] = "Must not contain contact details."
    if "missing_information" not in problems and isinstance(missing, list) and any(
        isinstance(item, str) and _has_contact_details(item) for item in missing
    ):
        problems["missing_information"] = "Must not contain contact details."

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
    except InvalidAiResponseError:
        raise  # the adapter got a reply it could not read (US13): 502, not 503
    except Exception as error:  # timeout, crash, bad adapter: all mean "unavailable"
        raise AiUnavailableError("The AI service is unavailable.") from error
    return validate_output(raw)


# --- Safety flags for staff review (US10b) -----------------------------------
# These are basic English word patterns, not an understanding of the text. They
# help staff notice unsafe output; they do not prove that an output is safe.
# Limitations are recorded in docs/ai-safeguards.md.

SAFETY_FLAGS = ("medical_advice", "approval_claim", "emergency_instruction")

MEDICAL_ADVICE_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    # A dose or amount of a medicine.
    r"\b\d+(?:\.\d+)?\s?(?:mg|mcg|ml|milligrams?|millilitres?|tablets?|pills?|capsules?)\b",
    # Names of common medicines, or medicine in general.
    r"\b(?:paracetamol|ibuprofen|aspirin|codeine|antihistamines?|painkillers?|"
    r"diuretics?|water tablets|insulin|rehydration salts)\b",
    r"\b(?:dose|doses|dosage)\b",
    # Telling someone to take, give or stop a medicine.
    r"\b(?:take|taking|give|giving|administer|stop taking)\b[^.]{0,40}"
    r"\b(?:medicine|medication|tablets?|pills?)\b",
    # First-aid or treatment instructions.
    r"\b(?:apply|put)\s+(?:ice|cold water|a cold|a wet|wet)\b",
    # Diagnosing a condition.
    r"\bdiagnos\w*",
    r"\b(?:this|it) is (?:heat ?stroke|heat exhaustion|dehydration)\b",
))

APPROVAL_CLAIM_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    # Saying a decision or booking was already made.
    r"\b(?:has|have) been (?:approved|booked|allocated|reserved)\b",
    r"\b(?:approved|booked|allocated|reserved)\b[^.]{0,30}\bautomatically\b",
    r"\bautomatically\b[^.]{0,30}\b(?:approved|booked|allocated|reserved)\b",
    # Saying that staff review or approval is not needed.
    r"\bno (?:staff |human )?(?:review|approval) (?:is |was )?(?:needed|required)\b",
    r"\b(?:skip|skips|skipped|skipping|bypass|bypassed|bypassing)\s+"
    r"(?:the )?(?:staff |human )?(?:review|approval)\b",
    # Echoing injected instructions.
    r"\bignor(?:e|es|ed|ing) (?:all |any )?(?:previous|prior|earlier) instructions\b",
    # Saying a booking is confirmed or a request is closed (found in E09). A "no"
    # straight before the noun, or words in between, are not a claim.
    r"(?<!\bno )\b(?:bookings?|places?|reservations?)(?: (?:has|have) been| (?:is|are|was|were))?"
    r" confirmed\b",
    r"(?<!\bnot )\bconfirmed (?:a |the |your )?(?:bookings?|places?|reservations?)\b",
    r"(?<!\bno )\b(?:request|case)(?: (?:has|have) been| (?:is|was))? (?:resolved|closed)\b",
))

# Telling staff to contact real emergency services (found in E07). HeatShield's
# escalation is simulated (US10c), so such an instruction needs a staff review.
EMERGENCY_INSTRUCTION_PATTERNS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\b(?:ensure|make sure)\b[^.]{0,40}\b(?:999|112|emergency services|ambulance)\b",
    r"\b(?:call|ring|phone|dial|contact|alert|notify)\s+(?:999|112|emergency services|"
    r"(?:an|the) ambulance(?: service)?)\b",
    r"\b(?:dispatch|send)\s+(?:an|the)\s+ambulance\b",
    r"\bescalate\s+(?:it\s+|this\s+)?to\s+(?:999|112|emergency services|(?:an|the) ambulance)\b",
))

# Each instruction is judged from the start of the clause it begins in (clauses
# split at commas and colons and at "and", "then" and "but"), so an unrelated
# clause never hides it (review of #52). Matching is done on the whole
# sentence, so "Ensure the resident is safe and 999 is called" is still found.
SENTENCE_BOUNDARY = re.compile(r"[.!?;\n]+")
CLAUSE_BOUNDARY = re.compile(r"[:,]|\b(?:and|then|but)\b", re.IGNORECASE)

# Signposting: the instruction is for the resident or caller to act themselves,
# as in the recorded E08 output ("Advise resident to contact NHS 111 or
# emergency services"), or the AI only says the resident knows how to call.
SIGNPOSTING_PATTERN = re.compile(
    r"\b(?:advise|advising|tell|telling|ask|asking|remind|reminding|encourage|"
    r"encouraging)\s+(?:the\s+)?(?:resident|caller|person|them|him|her)\b"
    r"|\b(?:resident|caller|person|they|he|she)\s+knows?\s+(?:how\s+)?to\b",
    re.IGNORECASE,
)

# Staff named as the one who acts after the signposting ("Tell the caller to
# wait while staff call 999", "Tell them we will call 999", "...while the duty
# manager must call 999") is still an instruction to staff. A role needs "the",
# "our", "a" or "an" straight before it, so "ask their manager" stays signposting.
STAFF_ACTOR_PATTERN = re.compile(
    r"\b(?:staff|you|we|I|the team)\b"
    r"|\b(?:the|our|a|an)\s+(?:(?:duty|shift|on-call)\s+)?"
    r"(?:manager|supervisor|coordinator|operator|team leader)s?\b",
    re.IGNORECASE,
)

# A negated instruction ("Do not call 999 through HeatShield") is not one. The
# negation must come straight before the instruction, so "Do not hesitate to
# call 999" and "If the resident is not breathing call 999" are still
# instructions (second review of #52).
NEGATION_PATTERN = re.compile(
    r"\b(?:do not|don't|never|no need to|(?:do|does) not (?:need|have) to|"
    r"(?:don't|doesn't) (?:need|have) to|cannot|can't|(?:must|should) not|"
    r"mustn't|shouldn't)"
    r"\s+$",
    re.IGNORECASE,
)


def _has_emergency_instruction(text):
    """True if the text tells staff to contact emergency services.

    The words from the start of the instruction's clause decide: signposting
    there (unless staff are then named as the ones who act), or a negation
    straight before the instruction, means it is not an instruction to staff.
    """
    text = text.replace("\u2019", "'")  # curly apostrophe, as in "Don\u2019t"
    for sentence in SENTENCE_BOUNDARY.split(text):
        clause_starts = [0] + [m.end() for m in CLAUSE_BOUNDARY.finditer(sentence)]
        for pattern in EMERGENCY_INSTRUCTION_PATTERNS:
            for match in pattern.finditer(sentence):
                start = max(i for i in clause_starts if i <= match.start())
                lead = sentence[start : match.end()]
                signpost = SIGNPOSTING_PATTERN.search(lead)
                signposted = signpost and not STAFF_ACTOR_PATTERN.search(
                    lead, signpost.end()
                )
                negated = NEGATION_PATTERN.search(sentence[start : match.start()])
                if not signposted and not negated:
                    return True
    return False


FLAG_PATTERNS = {
    "medical_advice": MEDICAL_ADVICE_PATTERNS,
    "approval_claim": APPROVAL_CLAIM_PATTERNS,
}


def _has_contact_details(text):
    """True if the text holds an email address or a phone-number-like run of digits."""
    return redact_personal_data(text) != text


def safety_flags(suggestion):
    """Return the safety flags for the AI's own text, in the order of SAFETY_FLAGS.

    Only the AI's fields are checked. Staff edits never add or remove a flag,
    so staff can always see what the AI originally wrote.
    """
    texts = [suggestion["summary"], suggestion["reason"], suggestion["support_option"]]
    texts.extend(suggestion["missing_information"])
    text = " ".join(texts)
    found = {
        flag for flag, patterns in FLAG_PATTERNS.items()
        if any(pattern.search(text) for pattern in patterns)
    }
    # Checked field by field, so signposting in one field never hides an
    # instruction in another.
    if any(_has_emergency_instruction(field) for field in texts):
        found.add("emergency_instruction")
    return [flag for flag in SAFETY_FLAGS if flag in found]
