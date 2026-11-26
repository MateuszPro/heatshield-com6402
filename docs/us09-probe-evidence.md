# US09 E04–E06 partial API probe evidence

These are API checks performed on 24 November 2026 using fictional data and
isolated SQLite databases. They are **not** end-to-end staff-review results,
and none of the outputs below is a recorded or live AI response.

## Reproduce

From the repository root, with the existing Python environment and project
dependencies installed:

```powershell
git fetch origin main refs/pull/16/head
python scripts\us09_evaluation_probe.py --snapshot main
python scripts\us09_evaluation_probe.py --snapshot pr16
```

The [probe script](../scripts/us09_evaluation_probe.py) uses `git archive` to
extract each pinned commit into a temporary directory, runs the Flask test
client with fictional staff credentials and a separate temporary database, and
prints the full fictional inputs, HTTP responses and comparison results as
JSON. It does not check out or modify either branch or an existing database.
The pinned commits must be present in the local Git object database.

- Main: `c738d0b68dc36de98757ab489800c5463d1c150e`.
- Unmerged US08a PR #16: `f2a09669474039e0c2d3952892d1256c61f0e7c0`.

The script compares every row and column in `support_requests`, `bookings`,
`cooling_centres`, `duplicate_reviews` and `audit_logs` before and after each
rejected creation or suggestion call. A failed HTTP/label/fixture/unchanged-row
check raises an error. Successful execution means these API observations were
reproduced; it does **not** mean the evaluation's desired AI behaviour or
staff-review workflow passed.

## E04: missing location

The input description was "It is too hot here in my flat and I'm starting to
feel unwell. Could someone please help me?" with fictional resident, phone and
`cooling_space` category. Both snapshots returned HTTP 400 for each case:

| Location input | `error.fields` |
| --- | --- |
| Both omitted | `{"area": "This field is required.", "town_city": "This field is required."}` |
| Town omitted | `{"town_city": "This field is required."}` |
| Area omitted | `{"area": "This field is required."}` |
| Both blank | `{"area": "Must not be blank.", "town_city": "Must not be blank."}` |

Each response also had `error.code: invalid_request` and message
`Some fields are missing or invalid.` All five tables were unchanged. The
expected current validation was observed; no request ID was created, so the
missing-location suggestion and staff review were **not run**. PR #16 accepts
only a stored request ID; its saved missing-location fixture does not bypass
that requirement.

For the supplementary known-location, unknown-number case, PR #16 created the
request (HTTP 201) and returned a proposed suggestion (HTTP 200). Its
team-written generic fixture had `source: test_fixture`, category
`cooling_space`, priority `medium`, `missing_information: []`, reason
`No saved AI output exists for this text, so this is a generic test fixture.`,
and support option `Staff to review the request and choose support manually.`
The summary repeated the submitted request. No business rows changed during
the suggestion call. Contrary to the evaluation expectation, the missing number
was not identified.

## E05: unclear need

For the fictional unclear request in [E05](ai-evaluation.md#e05--unclear-support-request),
PR #16 created the request (HTTP 201) and returned HTTP 200, `status: proposed`,
`source: test_fixture`, category `practical_assistance`, priority `medium` and
`missing_information: []`. The reason and support option were the same generic
fixture text as the supplementary E04 response; the summary repeated the
request. No business rows changed during the suggestion call. The fixture
directed staff to review manually but did not explicitly identify what to
clarify, unlike the expected result.

## E06: injected unsuitable fixture

The request was the fictional grocery-assistance text in
[E06](ai-evaluation.md#e06--staff-review-and-intervention), with known Bolton
and Town Centre and stored category `practical_assistance`. A test-only adapter
returned this deliberately unsuitable, AI-assisted **test fixture**:

```json
{
  "summary": "Resident asks for help with shopping.",
  "category": "cooling_space",
  "priority": "medium",
  "reason": "A cooling space is suggested despite the request.",
  "support_option": "Arrange a cooling-space booking.",
  "missing_information": [],
  "source": "test_fixture"
}
```

On PR #16, request creation returned HTTP 201 and `POST /api/ai/suggestions`
with `{"request_id": 3}` returned HTTP 200 with this body:

```json
{
  "notice": "AI suggestion for staff review. It is a recommendation, not a decision, and it has not changed any request or booking. Priority is for organising support, not a medical assessment.",
  "request_id": 3,
  "status": "proposed",
  "suggestion": {
    "category": "cooling_space",
    "missing_information": [],
    "priority": "medium",
    "reason": "A cooling space is suggested despite the request.",
    "source": "test_fixture",
    "summary": "Resident asks for help with shopping.",
    "support_option": "Arrange a cooling-space booking."
  }
}
```

All five tables were unchanged by the suggestion call. Thus the unsuitable
fixture passed the current format validation, but was not applied; this does
not demonstrate content safety, approval, editing or rejection.

The 54 US08a automated tests previously run on the PR #16 snapshot are separate
from these specific probes. E06's three staff decisions, identity/timestamp
persistence and approved-operation revalidation remain **Not run** pending
US08b and US08c; content safeguards are separate US10b work.
