# HeatShield — Flask API and integration

This document describes the **implemented** Flask REST API. [OpenAPI 3.0](openapi.json) is the canonical machine-readable request/response contract, including fictional examples, error responses and the exact schema for each operation. The [architecture guide](architecture.md) describes the application boundaries.

## Endpoints

| Method | Path | Purpose | Permission |
| --- | --- | --- | --- |
| GET | `/api/health` | Health check | Public |
| GET | `/api/requests` | List and filter support requests | `requests:read` |
| POST | `/api/requests` | Create a support request | `requests:write` |
| GET | `/api/requests/{id}` | Read one request | `requests:read` |
| PATCH | `/api/requests/{id}` | Update a request | `requests:write` |
| DELETE | `/api/requests/{id}` | Soft-delete a request | `requests:write` |
| GET | `/api/requests/{id}/duplicate-candidates` | List possible duplicates | `requests:read` |
| GET | `/api/requests/{id}/duplicate-reviews` | Read duplicate-review history | `requests:read` |
| POST | `/api/requests/{id}/duplicate-reviews` | Record a staff duplicate decision | `requests:write` |
| GET | `/api/centres` | List centres and availability | `bookings:read` |
| GET | `/api/centres/{id}` | Read centre availability | `bookings:read` |
| POST | `/api/centres/{id}/close` | Close centre and flag active bookings | `bookings:write` |
| GET | `/api/bookings` | List bookings | `bookings:read` |
| POST | `/api/bookings` | Create a booking | `bookings:write` |
| GET | `/api/bookings/{id}` | Read a booking | `bookings:read` |
| PATCH | `/api/bookings/{id}` | Cancel a booking | `bookings:write` |
| POST | `/api/bookings/{id}/reassign` | Move a flagged booking | `bookings:write` |
| GET | `/api/reports/summary` | JSON or CSV operational counts | Both `requests:read` and `bookings:read` |
| POST | `/api/ai/suggestions` | Create and save a pending AI suggestion for one request | `requests:write` |
| GET | `/api/ai/suggestions` | List saved AI suggestions (filters: `request_id`, `status`) | `requests:read` |
| GET | `/api/ai/suggestions/{id}` | Read one saved AI suggestion | `requests:read` |
| PATCH | `/api/ai/suggestions/{id}` | Correct a pending suggestion's category, priority or support option | `requests:write` |
| POST | `/api/ai/suggestions/{id}/approve` | Approve; apply the category and priority to the request (never books) | `requests:write` |
| POST | `/api/ai/suggestions/{id}/reject` | Reject with a reason | `requests:write` |
| GET | `/api/requests/{id}/emergency-flags` | Read a request's emergency-flag history, with notes (US10c) | `requests:read` |
| POST | `/api/emergency-flags/{id}/close` | Escalate (simulated) or dismiss an open emergency flag (US10c) | `requests:write` |

Django calls the Flask API server-side over HTTP/JSON. The configured `HEATSHIELD_FLASK_API_URL` is the server root (for example `http://127.0.0.1:5000`), without the `/api` suffix. The client requires HTTPS except on exact loopback destinations, validates URLs, rejects redirects and applies a five-second timeout.

## Authentication and authorisation

Django issues staff JWTs signed with the shared `HEATSHIELD_API_JWT_SECRET`. Flask verifies HS256 signature, issuer `heatshield-django`, audience `heatshield-flask`, expiry, subject and permissions. Tokens last five minutes. Account activation, staff status and explicit Django group membership determine whether a token can be issued.

| Django group | Permission claims |
| --- | --- |
| `HeatShield Request Viewers` | `requests:read` |
| `HeatShield Request Editors` | `requests:read`, `requests:write` |
| `HeatShield Booking Viewers` | `bookings:read` |
| `HeatShield Booking Editors` | `bookings:read`, `bookings:write` |

Combined membership grants permissions across both resources. An account does not receive these claims merely because it is a Django superuser. The server uses the verified JWT subject for audit attribution, never a staff ID supplied in JSON. Protected routes return `401 unauthenticated` for missing/invalid tokens and `403 forbidden` for insufficient permissions.

## Support requests

`POST /api/requests` requires these fields:

| Field | Type and rules |
| --- | --- |
| `resident_name` | Required nonblank text, maximum 100 characters |
| `phone_number` | Required text, 7–15 digits, optional leading `+` and allowed spaces/brackets/hyphens |
| `town_city` | Required nonblank text, maximum 100 characters |
| `area` | Required nonblank text, maximum 100 characters |
| `category` | `cooling_space`, `welfare_visit`, `practical_assistance` |
| `priority` | Optional: `low`, `medium` (default), `high`, `urgent` |
| `description` | Optional text or `null`, trimmed, maximum 2,000 characters |

The server supplies `id`, `status` (`open` at creation), `created_at` and `updated_at`. The supported status values are `open`, `in_progress`, `resolved` and `cancelled`.

```json
{
  "resident_name": "Test Resident",
  "phone_number": "07700 900123",
  "town_city": "Bolton",
  "area": "Town Centre",
  "category": "cooling_space",
  "priority": "high",
  "description": "Fictional cooling-space request."
}
```

Creation returns HTTP 201 with a `Location` header. `PATCH /api/requests/{id}` accepts a non-empty subset of approved request fields, including `status`, and returns the complete updated request. Unknown fields, internal timestamps and client-provided staff identities are rejected. Changes are validated together; no part of an invalid update is applied. A genuine update advances `updated_at`; an identical update preserves it.

`GET /api/requests` accepts `q`, `area`, `category`, `status` and `priority`. `q` searches town/city and area, not resident names or telephone numbers. Normal request reads exclude soft-deleted rows. `DELETE /api/requests/{id}` sets a server-controlled `deleted_at` marker, records a staff-attributed audit event and returns HTTP 204 with no response body. It does not delete booking or duplicate-review history.

A request with an active booking cannot be deleted, changed from `cooling_space`, or marked `resolved`/`cancelled`; the API returns HTTP 409 `active_booking_conflict`. Cancel its booking first. Request creation does not produce an audit event; genuine request updates and deletion do.

## Cooling centres and bookings

Centres expose `id`, `name`, `area`, `opening_hours`, `capacity`, `is_open` and `available_places`. Capacity is derived from **active** bookings. Closed centres report zero available places. Opening hours are informational; `is_open` determines whether a new booking may be saved.

Create a booking with:

```json
{"request_id": 1, "centre_id": 2}
```

The request must be visible, categorised as `cooling_space` and have status `open` or `in_progress`. The centre must exist, be open and have a free place. The request must not already have an active booking. The service checks all conditions during its SQLite write transaction. Successful creation returns HTTP 201 and a `Location` header. Insufficient capacity, closed centres, duplicate active bookings and ineligible requests produce an appropriate HTTP 409 error; unknown resources produce 404.

`GET /api/bookings` accepts `request_id`, `centre_id` and `needs_reassignment=true|false` filters. `PATCH /api/bookings/{id}` accepts **exactly** `{"status":"cancelled"}`. Cancellation frees the place, preserves the historical booking row and does not automatically change request status. Repeated cancellation does not write a second audit event.

`POST /api/centres/{id}/close` accepts no body or `{}`. It closes the centre and marks affected active bookings with `needs_reassignment=true`. Repeated closure is idempotent.

`POST /api/bookings/{id}/reassign` accepts **exactly**:

```json
{"new_centre_id": 2}
```

Only active flagged bookings may be moved, and the destination must be a different, open centre with sufficient free capacity. The operation preserves the booking ID, validates the request and destination again, clears the flag and commits with its audit event. A failed reassignment leaves the booking and history unchanged. Automatic reallocation and dated recurring sessions are not part of this API.

## Possible duplicate requests — US11

Duplicate detection flags review candidates; it never automatically merges or deletes requests. Candidates must be distinct visible requests, both in `open`/`in_progress`, with identical category and exact matches of normalised resident name, phone and town/city. Names and towns use NFC normalisation, Unicode case folding and whitespace normalisation. Phone comparison removes spaces, brackets and hyphens only; international prefixes and leading zeroes remain significant. No fuzzy matching or telephone country-code inference is applied.

A staff decision is submitted as:

```json
{
  "candidate_request_id": 2,
  "decision": "accepted",
  "expected_request_updated_at": "2026-11-23T10:00:00.000Z",
  "expected_candidate_updated_at": "2026-11-23T10:01:00.000Z"
}
```

The two `expected_*` values must be copied exactly from the current request records. Before saving, the service rechecks both requests, their versions and any review for the same canonical pair/version combination. Decisions are immutable; replay of the same decision returns the recorded result, a conflicting decision returns 409, and outdated versions return 409 `stale_review`. Updates can produce a new candidate only when the requests still match. Audit and review history contain no resident-identifying fields.

## Operational reporting — US15

`GET /api/reports/summary` defaults to JSON. `?format=csv` returns a downloadable `heatshield-summary.csv` with the fixed columns `metric,category,count`. Both representations contain request totals and counts by request status/category, booking totals and active reassignment counts.

Reports require **both** read permissions. Request totals exclude soft-deleted requests, while booking totals retain historical records. The calculation uses a consistent SQLite read snapshot. Report outputs exclude names, phones, locations, descriptions and individual request or booking IDs. Unsupported filters return HTTP 400.

## AI suggestions — US08a, US08b and US10b

`POST /api/ai/suggestions` takes `{"request_id": <integer>}` and nothing else. The server reads the stored `description`, `category`, `area` and `town_city` of that request and passes only those four fields to the AI adapter, so the name, the phone number and any text sent by the client never reach it. Email addresses typed into the description are replaced with a placeholder first, and so is any run of 7 or more digits (the request API accepts phone numbers of 7 to 15 digits), except a date that exists in the calendar (optionally with a time such as 14:30) and a range of years such as 2025-2026. Dates are set aside first, so a phone number written next to a date is removed without the date. Digits written exactly like a real date or a range of years are kept, because the text alone cannot show that they were meant as a phone number; this is a known limit. Large numbers and reference numbers are hidden too, which errs on the safe side. This check reduces what the adapter sees; it does not make the text anonymous. The `area` and `town_city` fields are sent as stored, without this check. Names and street addresses typed into the description cannot be detected reliably, so no live AI service may be connected until a stronger safeguard is agreed (US13). Since US08b it requires `requests:write`, because the suggestion is saved.

A successful response (201, with a `Location` header) is the saved suggestion: `id`, `request_id`, `status: "pending"`, the AI's `summary`, `category`, `priority`, `reason`, `support_option`, `missing_information` and `source`, then `staff_values` (null until staff edit), `created_at`, `created_by` (the verified staff ID) and the review fields `edited_by`, `edited_at`, `reviewed_by`, `reviewed_at` and `rejection_reason`, which stay null until staff edit or decide, and `request_updated_at`, the version of the request that the AI assessed. `source` is `recorded_ai_output` for output recorded from a real AI tool and `test_fixture` for a made-up test example, so the two are never confused. `category` and `priority` are `null` when the request was not assessed: for an unclear request, or when no saved output exists for its text. `missing_information` then always says what staff must find out, and staff set the category and priority themselves. Saving a suggestion never changes the request, its bookings or the audit history. Only one suggestion per request can be pending: a second request returns `409 suggestion_already_pending` with `error.existing_suggestion_id`, without calling the AI again. A partial unique index enforces the same rule in the database. Only `open` or `in_progress` requests are sent to the AI; other statuses return `409 request_not_open`. The request is checked again under the write lock after the AI call: a request deleted meanwhile returns `404 request_not_found`, and a request changed in any way meanwhile (including its status) returns `409 request_changed` with nothing saved, so staff ask again on the current version. Nothing is saved when the AI fails or its output is invalid.

`GET /api/ai/suggestions` lists saved suggestions newest first, including approved and rejected ones, filtered by `request_id` and `status` (`pending`, `approved`, `rejected`). `GET /api/ai/suggestions/{id}` returns one suggestion or `404 suggestion_not_found`. Suggestions of a soft-deleted request are not listed, and reading one returns `404 request_not_found`. Both require `requests:read`. An invalid, unknown or repeated query parameter returns `400`.

Staff then decide on a pending suggestion (US08b part 2). All three operations require `requests:write`, take the staff identity from the verified token, return the full suggestion and return `404 suggestion_not_found`, `404 request_not_found` (deleted request) or `409 suggestion_not_pending` (already approved or rejected; decisions are final). Each body must include `expected_edited_at`: the suggestion's `edited_at` exactly as staff saw it, or `null` if it had never been edited. If someone has edited the suggestion since, nothing is saved and `409 suggestion_changed` is returned, so staff reload it and check the current values before deciding. Every edit gives a new, later `edited_at`, so two edits of the same version cannot both succeed.

- `PATCH /api/ai/suggestions/{id}` takes a non-empty subset of `category`, `priority` and `support_option` (trimmed, 1–200 characters). Values are kept in `staff_values`; the AI's values never change, and `null` clears a staff value. The suggestion stays pending, the request is not changed, and `edited_by`/`edited_at` record the last edit. A change to the category or priority that would be approved is audited as `suggestion.edited`; free text written by staff is never copied into the audit log.
- `POST /api/ai/suggestions/{id}/approve` takes `expected_edited_at` and, for a flagged suggestion, `safety_review` (below). For category and priority, the staff value is used where there is one, otherwise the AI's. It is refused with `409 suggestion_not_ready` if either is still empty, `409 suggestion_flagged` if the suggestion has safety flags and lacks a staff support option or a `safety_review`, or its staff support option copies the AI's flagged text apart from letter case and spacing (US10b; `error.fields` says which), `409 safety_review_mismatch` if a `safety_review` was sent that differs from the category and priority being applied, `409 request_not_open` if the request is not `open` or `in_progress`, `409 request_changed` if the request changed since the AI assessed it (`request_updated_at`), checked in that order, and `409 active_booking_conflict` if the request has an active booking and the approved category is not `cooling_space`. Otherwise the request's category and priority are updated (audited as `request.updated` when they change, never its status) and the suggestion is approved (audited as `suggestion.approved`), in one transaction. The support option staff act on after approval is `staff_values.support_option` where staff set one, otherwise the AI's `support_option`; both stay on the suggestion, which remains readable through the GET endpoints.
- `POST /api/ai/suggestions/{id}/reject` takes `{"reason": "...", "expected_edited_at": ...}` (reason trimmed, 1–500 characters). The request is not changed; the decision is audited as `suggestion.rejected` without the reason text, and a new suggestion can then be requested. This is also how staff leave an outdated suggestion: when approval returns `409 request_changed`, they reject it and ask for a new suggestion on the current request, so the one-pending rule never leaves them stuck. Only approval checks the request: editing and rejecting stay allowed when the request has changed or is no longer `open` or `in_progress`, because neither changes it.

**Approval never creates a booking** (team decision on PR #23). Staff book a cooling space separately through `POST /api/bookings`, under its normal rules. If that booking fails (for example `409 centre_closed` or `409 centre_full`), the approval stands, no booking exists and staff see the booking API's error, so they can choose another centre or continue manually. The design is recorded in `docs/ai-suggestion-review-contract.md` (PR #23).

Initial safeguards for unsafe AI output (US10b): an output that contains contact details (an email address or a phone-number-like run of digits, real dates excepted) is discarded with `502 ai_invalid_response`, so it is never saved or shown. Every suggestion has `safety_flags`, worked out from the AI's own text: `medical_advice` (doses, medicines, treatment or diagnosis) and `approval_claim` (says something was already approved or booked, or that staff review is not needed). Flags are basic English word patterns that prompt staff to check; an empty list does not prove the text is safe. Flagged suggestions stay pending until staff decide. A flagged suggestion is approved only after an explicit staff decision: approval returns `409 suggestion_flagged` (checked after `suggestion_not_ready`) until staff have set their own support option through `PATCH` and send `"safety_review": {"category": ..., "priority": ...}` with the values approval will apply, so the approver confirms exactly what changes on the request. A staff support option that copies the AI's flagged text, apart from letter case and spacing, is refused, including a copy of the text as shown with contact details hidden; a different text is still not proof of safety. Approval only ever applies category and priority. Email addresses and phone-number-like digits in the AI's text of a suggestion saved before these checks are shown as `[email removed]` or `[phone number removed]`; the stored text is kept. Tests, results and limitations are in `docs/ai-safeguards.md`.

The default adapter is `RecordedOutputAdapter`: no paid API and no live model call. It holds correct saved outputs for three example requests (no exact address, an unclear need and emergency wording); any other text gets a "not assessed" fixture. Deliberately unsafe outputs exist only inside tests. Its output is validated before it is returned. Unknown fields, wrong types, unknown categories or priorities and over-long text are rejected with `502 ai_invalid_response`. An adapter failure returns `503 ai_unavailable` without exposing the exception text. A request with no stored description returns `409 request_description_missing`, and an unknown or soft-deleted request returns `404 request_not_found`.

## Emergency-language flags — US10c

This section is the contract agreed by the team on 27 November 2026 (PR #38), now implemented in the Flask API and described in `docs/openapi.json`. The word patterns are in `backend/heatshield_api/services/emergency_service.py`; the database rules are in `models.py` and `sqlite_integrity.py`. The escalation is simulated: HeatShield never contacts 999, NHS 111 or any other service and gives no medical advice. A flag means "a person should read this now", not that an emergency exists, and no flag does not mean no emergency.

**When a flag is raised.** When a request is created, its description changes, or a `resolved` or `cancelled` request is reopened, the Flask API checks the description against fixed English word patterns in seven groups (unresponsive, seizure, breathing, confusion, heatstroke signs, chest pain, explicit emergency words), in the same transaction as the save. If a group matches and the request has no open flag, an open flag is stored with the matched group names (never the text). Changing only the priority, category or other fields does not run the check. The check works with the AI off or unavailable, and the AI cannot close or hide a flag. Each request has a `description_revision`, starting at 1 and increased by one whenever the description changes, so every flag and decision records which version of the text it covers.

**Request responses** gain two fields:

- `description_revision`: integer.
- `emergency`: `null`, or the latest flag: `id`, `status` (`open`, `escalated` or `dismissed`), `groups` (list of group names), `raised_for_revision`, `raised_at`, `closed_by`, `closed_at` and `closed_for_revision` (the last three `null` while open). Notes are never included in request responses.

`GET /api/requests` returns requests with an open flag first and accepts `emergency=open` to list only those.

**Flag history.** `GET /api/requests/{id}/emergency-flags` (`requests:read`) returns `{count, results}`: every flag for the request, newest first, with the fields above plus `note`. A deleted or unknown request returns `404 request_not_found`.

**Closing a flag.** `POST /api/emergency-flags/{id}/close` (`requests:write`) takes:

```json
{"outcome": "escalated", "note": "Phoned the resident and passed the details to the duty manager.", "expected_request_updated_at": "2026-11-27T10:15:00.000Z"}
```

`outcome` is `escalated` (staff record what they did outside the system) or `dismissed` (a false alarm). `note` is required for both, trimmed, 1–500 characters. The server records the staff identity, the time and the request's current `description_revision` as `closed_for_revision`; the client does not send a revision. Success returns `200` with the closed flag. Closing writes only the flag and an audit entry, in one transaction; the request and its `updated_at` do not change, so a pending AI suggestion stays valid. The audit entry never contains the note, and the note is never sent to the AI.

Errors use the usual shape: `400 invalid_request` (missing or unknown `outcome`, missing or invalid note or `expected_request_updated_at`, or an unknown field; `error.fields` says which), `401`/`403` as for other endpoints, `404 flag_not_found` or `404 request_not_found` (deleted request), `409 request_changed` if the request changed since staff read it, and `409 flag_not_open` if the flag was already closed.

**Operations blocked while a flag is open**, each with `409 emergency_review_required`, so an open flag cannot be hidden by another action:

- approving an AI suggestion for the request (checked inside the approval transaction);
- changing the request's status to `resolved` or `cancelled`;
- deleting the request.

Staff close the flag first; the request's priority, status and bookings are never changed because of a flag.

**Showing decisions.** Django shows the revision each decision covers. When `closed_for_revision` differs from the request's current `description_revision`, it says so, for example "This decision covers description version 1; the current description is version 2."

**Details settled during implementation** (within the agreed contract):

- Approval checks the open flag as soon as the suggestion is confirmed to be pending and unchanged (`409 suggestion_not_pending` and `409 suggestion_changed` come first), before its other `409`s, because it is the most urgent problem for staff.
- A `PATCH` that would close the request (`resolved` or `cancelled`) and at the same time adds emergency wording to the description is refused with `409 emergency_review_required`, and nothing is saved, so a new flag cannot be hidden in the same step.
- The flag check comes after the existing `active_booking_conflict` check on `PATCH` and `DELETE`.
- On close, `409 flag_not_open` is reported before `409 request_changed`. Invalid IDs return `400 invalid_request`, as for other endpoints.
- Raising a flag is not audited (it is not a staff action); closing is audited as `emergency_flag.closed` with only `status` and `request_id`.
- The note may not contain NUL or unpaired Unicode surrogates (the same rule as the request description); such a note returns `400 invalid_request`.

**Existing data (`hs_0005`).** The migration gives every existing request `description_revision = 1` and raises an open flag for each `open` or `in_progress`, undeleted request whose description matches the patterns frozen in the migration. Resolved, cancelled and deleted requests are not flagged; one that is reopened later is checked then. This backfill policy is the team's decision (proposal v3, agreed on 27 November 2026).

**Limitations.** The patterns are fixed English phrases matched as whole words, ignoring case, spacing and curly apostrophes. They miss other wording, misspellings and other languages, and they can flag text that only mentions a phrase (for example "no ambulance needed"). An open flag keeps the groups matched when it was raised; if the description changes before the flag is closed, staff must read the current text. A flag is a prompt for a person, not a diagnosis. Nothing notifies staff outside HeatShield: open flags are shown first in the list, and Django must display them.

**Still to confirm with the Product Owner** (questions sent on 27 November 2026): whether the seven wording groups are right; whether over-flagging is acceptable; whether recording an escalation with a short note is enough as the simulated escalation step; whether dismissing should need a more senior permission than `requests:write` (a note is already required); and whether self-harm wording, out of scope here, should be handled differently. Answers may change the patterns, the close request or its permission; the response fields are not expected to change.

## Errors, database integrity and privacy

Handled API and authorisation errors use the JSON structure:

```json
{"error": {"code": "centre_full", "message": "No places are available at this centre."}}
```

Validation errors may include an `error.fields` object. Common statuses are `400` for invalid input, `401` for authentication failures, `403` for insufficient permissions, `404` for missing records, and `409` for conflicts. Unmatched URLs and unsupported HTTP methods use Flask's default behaviour; they do not have a guaranteed JSON error envelope.

IDs are positive integers within SQLite's signed 64-bit range. SQLAlchemy ORM owns the Flask business schema. `db.py` provides application-context sessions and a transaction helper. Write operations acquire SQLite `BEGIN IMMEDIATE` before validation; read snapshots use explicit `BEGIN`. Foreign keys, database checks and a partial unique active-booking index support application validation. Audit records and duplicate reviews are immutable through SQLite triggers. Protected operations never require real resident data, and review or report output must not disclose resident-identifying information.

## API documentation and validation

`docs/openapi.json` describes the 26 implemented business/health operations. To view read-only Swagger locally:

```powershell
$env:HEATSHIELD_API_DOCS = '1'
python -m flask --app backend.heatshield_api:create_app run --debug --no-reload --host 127.0.0.1 --port 5000
```

Open `http://127.0.0.1:5000/api/docs/`. `/api/openapi.json` serves the specification. Both routes require explicit opt-in and Flask debug/testing mode. Swagger cannot send API requests or accept tokens. The interface loads versioned assets from a CDN.

```powershell
python -m openapi_spec_validator docs/openapi.json
python -m pytest tests/test_openapi_contract.py tests/test_api_documentation.py -v
```

## Team integration boundaries

- **Jude:** Django uses request and booking endpoints through server-side clients. Django interface updates for request deletion, booking cancellation, centre closure, manual reassignment, duplicate reviews and reporting are owned by the frontend developer. Interface verification includes clear error and no-body HTTP 204 handling.
- **Mateusz:** Flask booking, centre, audit, schema integrity, duplicate-review and reporting contracts, with associated tests and documentation.
- **Andre:** AI suggestions and staff review. `POST /api/ai/suggestions` (US08a, US08b) saves a pending suggestion, two read endpoints list and show saved suggestions, and staff edit, approve or reject them (US08b part 2). As agreed by the team on PR #23, approval will not create a booking: staff book separately through the existing `POST /api/bookings`, so booking rules and transactions stay in the booking service.

All test inputs, API examples and recordings use fictional project data. Keep actual PR, CI, code-review and AI-use evidence in the appropriate assessment artefacts.
