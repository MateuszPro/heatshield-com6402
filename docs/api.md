# HeatShield — API Integration Contract

**Contract baseline:** 0.2

**Owner:** Mateusz

**Module:** COM6402 Agile Programming

## 1. Architecture and ownership

- **Django:** The current Django interface provides staff login, logout, a home page and cooling-centre availability. Jude owns frontend customisation and support-request interface work; booking forms and the wider dashboard remain later interface work.
- **Flask API (shared codebase):** Jude implements support requests, Mateusz implements booking and related access control, and Andre owns the planned AI suggestion/approval operations.
- **SQLite:** One Flask-owned business database contains `support_requests`, `cooling_centres` and `bookings`. Audit records are planned. Django keeps authentication, groups and sessions in its separate database.
- **Integration:** Django calls Flask with HTTP and JSON and must not write booking records directly. `config.flask_client.get_cooling_centres()` currently supplies the server-side centre request.
- **Authentication:** The current implementation provides Django staff authentication and short-lived signed API tokens with the claims and permissions in Section 8.

**Local API base URL:** `http://127.0.0.1:5000/api`. Django's optional `HEATSHIELD_FLASK_API_URL` stores only the server address, defaulting to `http://127.0.0.1:5000`; the client adds `/api/centres`.

The configured base URL must be absolute HTTP or HTTPS, with a valid hostname and port, ASCII/IDNA hostnames and percent-encoded paths. Credentials, control characters, query strings and fragments are rejected before generating a token. Non-loopback destinations require HTTPS; HTTP is allowed only for exact `localhost` and literal loopback IP addresses such as `127.0.0.1` and `::1`. Hostnames are not resolved to decide this exception. Any base-path prefix is retained when appending `/api/centres`.

## 2. API endpoints and implementation status

### Implemented endpoints

| Method | Path | Purpose | Permission |
| --- | --- | --- | --- |
| GET | `/api/health` | Health check | Public |
| GET | `/api/centres` | Capacity, open status and availability | `bookings:read` |
| GET | `/api/bookings` | List and filter bookings | `bookings:read` |
| GET | `/api/bookings/{id}` | Retrieve one booking | `bookings:read` |
| POST | `/api/bookings` | Create a booking (US04c/US04d) | `bookings:write` |
| PATCH | `/api/bookings/{id}` | Cancel a booking | `bookings:write` |

Jude's existing `POST /api/requests` is described in Section 3.1 and currently remains unauthenticated. The booking implementation does not change that endpoint's access control.

### Planned later contracts

| Method | Path | Purpose | Story |
| --- | --- | --- | --- |
| POST | `/api/centres/{id}/close` | Close a centre and flag affected bookings | US04e |
| POST | `/api/bookings/{id}/reassign` | Move an existing booking | US04f |
| GET | `/api/requests/{id}/duplicate-candidates` | Suggest possible duplicate requests | US11 |
| POST | `/api/requests/{id}/duplicate-reviews` | Record a staff review | US11 |
| GET | `/api/reports/summary?format=json` | Aggregated statistics as JSON | US15 |
| GET | `/api/reports/summary?format=csv` | Aggregated statistics as CSV | US15 |

These endpoints are not implemented yet. Their contracts are retained for later work; closure and reassignment still need checking against Francis's detailed change request. Some features are optional enhancements.

## 3. Support request fields required from Jude

A booking references an existing support request through its integer **request_id**. The support request has an integer primary key **id**.

For duplicate detection we propose these support request fields:

| Field | Meaning |
| --- | --- |
| id | Unique support request ID |
| resident_name | Resident's full name |
| phone_number | Contact telephone number |
| town_city | Town or city |
| category | Assistance category (including cooling_space) |

Jude owns the rest of his request model and API, including status, priority and filtering. The extra resident fields are a proposed integration requirement and should be reflected in Jude's form/model after review. The booking table does **not** duplicate these personal details.

**Privacy (mandatory):** Use fictional residents in tests and demonstrations. Restrict access to residents' personal details. **Never include personal data, API keys or other secrets in AI prompts, AI input/context or source repositories.** In particular, `resident_name`, `phone_number`, identifying location details, personal descriptions and other identifying fields must **never** be sent to the AI. Provide only the minimum non-personal structured information needed for a suggestion. Do not include personal details in audit events or aggregated exports. Andre's AI integration must enforce this exclusion before any AI call.

### 3.1 Create support request — POST /api/requests (US04a)

Implemented by Jude in the Flask API. The fields and validation below describe the current code; the wider agreement of these values with the Django forms remains subject to the review points at the end of this subsection. Examples use fictional residents.

**Required fields** (all text, whitespace trimmed, 1-100 characters):

| Field | Rules |
| --- | --- |
| resident_name | Not blank |
| phone_number | Optional leading `+`, then digits, spaces, `()` and `-`; must contain 7 to 15 actual digits (so `-------` is rejected) |
| town_city | Not blank |
| area | Not blank; neighbourhood or ward used for area filtering |
| category | `cooling_space`, `welfare_visit` or `practical_assistance` |

**Optional field:** `priority` — `low`, `medium` (default), `high` or `urgent`.

**Set by the server (rejected with 400 if sent):** `id`, `status` (starts as `open`), `created_at`, `updated_at`. Any other unknown field is also rejected. The returned `id` is the integer later used as `request_id` by bookings.

Example request:

    {
      "resident_name": "Test Resident",
      "phone_number": "07700 900123",
      "town_city": "Bolton",
      "area": "Town Centre",
      "category": "cooling_space",
      "priority": "high"
    }

Success — **201 Created**, with header `Location: /api/requests/1`:

    {
      "id": 1,
      "resident_name": "Test Resident",
      "phone_number": "07700 900123",
      "town_city": "Bolton",
      "area": "Town Centre",
      "category": "cooling_space",
      "status": "open",
      "priority": "high",
      "created_at": "2026-11-20T10:00:00Z",
      "updated_at": "2026-11-20T10:00:00Z"
    }

Validation failure — **400 Bad Request**, `error.code` `invalid_request`, using the Section 7 envelope with an additional optional `fields` object naming each problem field:

    {
      "error": {
        "code": "invalid_request",
        "message": "Some fields are missing or invalid.",
        "fields": {
          "category": "Must be one of: cooling_space, welfare_visit, practical_assistance."
        }
      }
    }

| Cause | Example `fields` entry |
| --- | --- |
| Body missing, not valid JSON, or not a JSON object | none (message only) |
| Missing required field | `"area": "This field is required."` |
| Blank, non-text or over-long value | `"resident_name": "Must not be blank."` |
| Unknown category or priority | `"category": "Must be one of: ..."` |
| Invalid phone number (wrong characters, or fewer than 7 or more than 15 digits) | `"phone_number": "Must be a valid phone number with 7 to 15 digits."` |
| Server-set or unknown field sent | `"status": "This field is not accepted."` |

Messages never echo submitted personal details or internal database errors.

**Storage:** the `support_requests` table in a Flask-owned SQLite file, by default `instance/heatshield.sqlite3` (git-ignored). Tests use a temporary database through the `DATABASE` config key.

**Access control — currently unauthenticated:** `POST /api/requests` has **no authentication yet**. Section 7 requires staff authorisation for mutation endpoints and Trello US06a assigns protection of the support request operations to Jude, so this endpoint **must be protected under US06a before the integrated staff workflow is considered complete**. US04a deliberately does not add its own authentication scheme, and the endpoint does not accept a client-supplied staff identity. Section 8 describes the implemented staff token mechanism; Jude must integrate suitable support-request permissions separately. The endpoint should take staff identity from authenticated credentials only. Until protected, it must not be exposed beyond local development and testing.

#### Shared Flask SQLite database

`DATABASE` and `get_db()` in `backend/heatshield_api/db.py` provide the shared business database for Flask:

- `create_app()` sets `DATABASE` (normally `instance/heatshield.sqlite3`), accepts a temporary path in test configuration, and calls `init_db()`.
- `get_db()` opens one connection per Flask application context, uses `sqlite3.Row`, and enables `PRAGMA foreign_keys = ON` on that connection. `close_db()` closes it at context teardown. Routes and `BookingService` use this connection rather than separate business databases.
- `init_db()` creates missing tables and the active-booking index. Current tables are:

| Table | Current fields and constraints |
| --- | --- |
| `support_requests` | Integer autoincrement `id`; resident name, phone, town/city, area, category, status, priority and UTC timestamps. Category is constrained to the three values above. Jude owns this request model. |
| `cooling_centres` | Integer `id`, nonblank `name`, nonnegative `capacity`, and `is_open` constrained to 0 or 1. |
| `bookings` | Integer `id`, required `request_id` and `centre_id` foreign keys, `status` (`active` or `cancelled`), `needs_reassignment` (0 or 1), and UTC `created_at`/`updated_at`. |

The foreign keys link bookings to existing support requests and centres. The partial unique index `idx_bookings_one_active_per_request` on `bookings(request_id) WHERE status = 'active'` prevents a request from having two active bookings, including direct database writes. A cancelled booking remains in history and does not prevent a later active booking.

**Transaction behaviour:** `BookingService.create_booking()` and `cancel_booking()` issue `BEGIN IMMEDIATE` before reading and changing booking data. Creation checks eligibility, centre state, duplicate active bookings and capacity while holding the write transaction, then inserts and commits. Errors trigger rollback and are re-raised; unrelated failures are not hidden. Cancellation commits its status change, or rolls back the no-op transaction if the booking was already cancelled. The service owns its transaction; atomic AI approval is a follow-up requirement in Section 13.

**Schema follow-up:** `CREATE TABLE IF NOT EXISTS` is not a versioned migration mechanism and does not alter existing schemas. The team must agree ownership and a migration approach before changing existing business tables. Django's authentication migrations affect its separate database and do not migrate Flask's business database. No versioned Flask migration framework is currently configured.

**Not yet implemented in US04a:** updating requests (US04b), listing/filtering (US05) and duplicate detection (US11). Status currently has only the value `open`; US04b will define the full status list.

#### Field values: rationale and status of agreement

US04a currently implements the values below. The earlier contract recorded them as **proposals for wider team agreement**, because Trello US04a does not prescribe the values and US05 needs category, status, operational priority and area filters. Describing the current code does not imply that these open design decisions have been approved.

| Field | Proposed value(s) | Rationale | Needs agreement |
| --- | --- | --- | --- |
| `town_city` | free text | Required by Section 3 for duplicate detection and identifies the resident's town or city | Already requested by Section 3 |
| `area` | free text, required | US05 needs an area filter, and `town_city` alone is too coarse for a large town or city. It describes the neighbourhood or operational area | Whether `area` should be required (not in Section 3), and whether it should become a fixed list |
| `category` | `cooling_space`, `welfare_visit`, `practical_assistance` | Names match the three Trello categories; `cooling_space` is the identifier the contract already uses for bookings | Whether the other two identifiers suit the Django forms |
| `priority` | `low`, `medium` (default), `high`, `urgent` | A simple ordered scale for operational priority; US05 filters on it | Whether these values and the default suit Django forms and the booking flow |
| `status` | `open` only so far | Trello US04b says the team agrees the status values; US04a only needs a starting status | Full status list, to be defined in US04b |

Mateusz's review asked about `area` and the category and priority values specifically. Django forms and the booking flow should treat these values as provisional until confirmed.

**Other points for confirmation:** the route `POST /api/requests`; the additional `fields` object in 400 responses; and database migration ownership (Section 15, point 4).

## 4. Centre availability — GET /api/centres

Example response (HTTP 200):

    [
      {
        "id": 1,
        "name": "Cooling Centre A",
        "capacity": 10,
        "is_open": true,
        "available_places": 3
      }
    ]

Return an empty JSON array when no centres exist.

For open centres: available_places = max(0, capacity - number of active bookings). Closed centres show zero bookable places. Availability is calculated from persistent records, not stored as a separate editable counter.

Jude may display this value, but **Flask must validate capacity again when saving a booking**.

## 5. Create booking — POST /api/bookings

Request:

    {
      "request_id": 12,
      "centre_id": 1
    }

Successful example response (HTTP 201 Created, Location: /api/bookings/25):

    {
      "id": 25,
      "request_id": 12,
      "centre_id": 1,
      "status": "active",
      "needs_reassignment": false,
      "created_at": "2026-11-23T10:30:00.000Z",
      "updated_at": "2026-11-23T10:30:00.000Z"
    }

**Current booking rules:**

- One active booking reserves one place for the single simulated heatwave session.
- The linked support request must exist and have category `cooling_space`.
- The centre must exist, be open and have free capacity.
- A support request can have at most one active booking.
- The JSON object must contain exactly `request_id` and `centre_id`; client input never supplies the authenticated staff identity.
- `BookingService` checks the business rules inside `BEGIN IMMEDIATE`, commits successful changes and rolls back failures. The partial unique index gives a second database-level duplicate-active-booking check.
- Audit events and AI approval integration remain later work. The shared service is the intended integration point; it does not currently make an approval and booking atomic together.

### Supported numeric IDs

All booking IDs accepted by the implemented endpoints use the inclusive range **1 to 9223372036854775807**, the largest positive signed 64-bit integer supported by SQLite. This applies to POST request/centre IDs, both list filters and GET/PATCH booking IDs. Validation happens before passing the ID to SQLite.

- POST IDs must be actual JSON integers. Booleans, floats and numeric strings are rejected.
- Query IDs must be nonempty ASCII decimal strings. Leading zeroes are accepted, so `0001` selects ID 1. Empty strings, signs, spaces, decimals, non-ASCII digits and zero are rejected.
- Query validation removes leading zeroes, checks significant length and compares the 19-digit boundary before calling `int()`. A 5,000-digit significant value is rejected without unbounded integer conversion. Valid 19-digit IDs within range are accepted.
- Out-of-range numeric IDs return **400** with `error.code = "invalid_request"`. A valid but absent ID still reaches the normal 404 response (`request_not_found`, `centre_not_found` or `booking_not_found`), or an empty list for a filter.
- Existing `<int:booking_id>` routing remains unchanged. Malformed or unmatched paths retain Flask's routing behaviour; The current API does not introduce a global JSON error handler for them.

## 6. View, filter and cancel bookings

- **GET `/api/bookings`** returns 200 and a list ordered by booking ID, including cancelled bookings. With no records it returns `[]`.
- Optional filters are `request_id`, `centre_id` and `needs_reassignment`. Supplied filters are combined. `needs_reassignment` accepts exactly `true` or `false`; duplicate filters, unknown names and invalid values return 400 `invalid_request`.
- **GET `/api/bookings/{id}`** returns 200 with one booking, or 404 `booking_not_found` for a valid absent ID.
- **PATCH `/api/bookings/{id}`** currently accepts only the exact cancellation object:

      {"status": "cancelled"}

Cancellation changes `status` to `cancelled`, clears `needs_reassignment`, updates the timestamp and releases capacity while preserving the booking record. Unknown valid IDs return 404. Invalid bodies return 400. Moving between centres is planned under the separate reassignment operation, not PATCH.

New booking timestamps use UTC ISO 8601 with milliseconds and a trailing `Z`; creation sets both timestamps to the same value. The first cancellation compares the current time, truncated to milliseconds, with the stored `updated_at` as timezone-aware datetimes inside the existing write transaction. If the clock has not advanced far enough or has moved backwards, cancellation uses the next representable millisecond after the stored value. Legacy whole-second timestamps remain supported, and `created_at` is never rewritten.

**Idempotent cancellation:** The first valid cancellation returns **200** with the updated booking. Repeating it returns **200** with the current representation without changing timestamps or capacity. The current application has no audit table or audit events yet. When auditing is implemented, the first cancellation must record one `booking.cancelled` event in the same transaction, and retries must not produce another success event.

## 7. Errors and access control

Implemented booking handlers use this error envelope:

    {
      "error": {
        "code": "centre_full",
        "message": "No places are available at this centre."
      }
    }

Clients should inspect `error.code` as well as HTTP status. Validation and business-error messages do not echo submitted personal details, tokens or database exception text.

| HTTP | Current `error.code` | Meaning |
| --- | --- | --- |
| 400 | `invalid_request` | Missing, malformed, unsupported or out-of-range fields/filters |
| 401 | `unauthenticated` | Missing, invalid or expired credentials, or malformed identity/permission claims |
| 403 | `forbidden` | Valid token lacks the required permission |
| 404 | `request_not_found` | Support request does not exist |
| 404 | `centre_not_found` | Centre does not exist |
| 404 | `booking_not_found` | Booking does not exist |
| 409 | `centre_full` | No bookable capacity |
| 409 | `centre_closed` | Centre is closed |
| 409 | `duplicate_active_booking` | Request already has an active booking |
| 409 | `request_not_cooling_space` | Request has another assistance category |
| 503 | `auth_unavailable` | Flask's API signing secret is not configured |

The 503 check occurs after a syntactically valid Bearer header is supplied; a missing header still returns 401. Authentication and permission decorators run before the matched booking handler validates input, so unauthenticated and under-permitted requests remain 401 and 403 respectively. Unexpected server failures are not broadly caught and disguised as input errors.

**Later error contracts retained:** `suggestion_not_found` (404), `invalid_reassignment` (409) and `suggestion_not_pending` (409) belong to the later AI/reassignment endpoints. Those features must use the same envelope. Unmatched/malformed paths keep existing routing responses.

The centre and booking APIs require the permissions in Section 2. Health remains public. Jude's support-request creation endpoint remains unauthenticated as described in Section 3.1; protection of that endpoint is still required separately. Invalid booking operations leave records and availability unchanged. Audit consistency requirements apply when auditing is implemented.

## 8. Authentication integration (D06 / US06a)

### Current authentication flow

1. Staff sign in through Django's `/login/` using `AdminAuthenticationForm`. Only active staff can sign in through that form. Staff page decorators also protect `/` and `/centres/`.

2. `config.api_tokens.issue_booking_token()` checks that the current user is authenticated, active staff with an ID and a recognised booking group. It generates the permissions from the Django database rather than trusting browser input.

3. `config.flask_client.get_cooling_centres()` sends a server-side `Authorization: Bearer <token>` request to Flask `/api/centres`, using a five-second HTTP timeout. Tokens and signing secrets are not rendered in browser HTML.

4. Flask's `require_permission()` verifies the token and required permission, then places the verified subject in `g.staff_user_id` for that request. Future audit code must use that identity, never a client-supplied `staff_id`.

| Token property | Current implementation |
| --- | --- |
| Algorithm | `HS256` only |
| Signing secret | `HEATSHIELD_API_JWT_SECRET`, shared by Django and Flask; separate from `DJANGO_SECRET_KEY` |
| `sub` | Django user's primary key as a nonblank string |
| `iss` | `heatshield-django` |
| `aud` | `heatshield-flask` |
| `iat` | Issue time |
| `exp` | Expiry set by Django to five minutes after issue |
| `permissions` | List of permission strings generated from the user's groups |

Flask requires `sub`, `iss`, `aud`, `iat` and `exp` during JWT decoding, then requires a nonblank string subject and a list of string permissions. Signature, issuer, audience and time validity are checked. Django issues five-minute tokens; Flask verifies expiry rather than enforcing a separate maximum lifetime rule. Flask does not query Django's groups on each request.

| Exact Django group | Issued permissions |
| --- | --- |
| `HeatShield Booking Viewers` | `bookings:read` |
| `HeatShield Booking Editors` | `bookings:read`, `bookings:write` |
| Neither group | Token generation refused; Django returns 403 |

Editor membership takes precedence if both groups are assigned. Superusers also need a booking group; `is_superuser` does not bypass this mapping. Django rejects inactive/non-staff users for token generation. Missing Django signing configuration raises a configuration error; it must be fixed in setup. Flask's missing signing configuration produces the 503 `auth_unavailable` response described above.

Django converts Flask HTTP/network/time-out failures, invalid JSON and a non-list centre response into a safe 503 page. A staff member without a booking group is rejected locally with 403 before an API call.

The authenticated client uses its own urllib opener and rejects HTTP 301, 302, 303, 307 and 308 redirects, including same-origin redirects and HTTPS-to-HTTP downgrades. Loopback HTTP connects directly regardless of environment proxies. HTTPS retains the default certificate checks and proxy support, and requests keep the five-second timeout. Invalid URL configuration and redirect responses use the same generic 503 page without exposing tokens or configuration details; no process-wide opener or proxy setting is changed.

### Setup and ownership

The current implementation supplies the shared staff-login and booking-token foundation as part of Mateusz's booking/access-control work. The local developer or deployment administrator creates users and the exact groups through Django Admin, as documented in [README.md](../README.md); The application does not automatically create accounts or provide public registration. Jude retains support-request access-control and frontend responsibilities, and Andre owns the future AI approval integration. This records the current implementation and setup responsibility, not a new team approval.

Keep signing secrets on the servers. Django's separate `DJANGO_SECRET_KEY` secures Django's own signed data. The existing Bootstrap templates, CSRF protection and POST logout remain in use.

## 9. Audit mechanism (D07, planned)

This retained later contract calls for Mateusz to implement a shared Flask audit function and SQLite `audit_logs` table; neither is currently implemented. Each event will contain:

- action (e.g. booking.created, booking.cancelled, booking.reassigned, centre.closed)
- entity_type and entity_id
- verified staff_user_id
- server-generated UTC created_at
- relevant non-sensitive details (for example, the previous/new centre IDs, or an AI `suggestion_id`)

For an AI approval/rejection, use the existing **verified `staff_user_id`** and include the `suggestion_id` in non-sensitive audit details; never accept an approving staff ID supplied by an AI model or client.

Audit records are append-only through normal application operations. Save the business change and its audit event atomically. Jude can call the same function for support request status changes; Andre can call it for AI approval/rejection events.

## 10. Centre closure and reassignment (D08/D09, planned)

**POST /api/centres/{id}/close:** Require authorised staff, close an existing centre, flag affected active bookings with needs_reassignment=true, preserve booking records, prevent new bookings and audit the action. Repeated closure should not create duplicate success audit events.

**GET /api/bookings?needs_reassignment=true:** This filter is already implemented. Later closure work will set the flags whose affected bookings Jude's interface needs to display.

**POST /api/bookings/{id}/reassign** request:

    {"new_centre_id": 2}

Validate that the existing booking is eligible and active, and the destination centre is open with free capacity. Update the **existing** booking ID, clear the reassignment flag, recalculate availability and audit old/new centre IDs, all within one transaction. Failed reassignments leave the original booking unchanged.

**Important:** Final behaviour is provisional until the detailed Product Owner centre-closure change request is reviewed. Automatic reassignment is out of scope.

## 11. Duplicate detection (D10, planned)

Mateusz will use Jude's existing support request data to flag **possible** duplicate requests by comparing normalised resident names, phone numbers and town/city, together with request category and relevant status.

- Do not assume matching contact information proves duplication.
- Staff can accept or reject suggested matches; no requests are automatically merged or deleted.
- A single support request cannot have two active cooling-space bookings.
- A possible match across distinct requests triggers a staff review; it should not silently delete data or automatically reject a legitimate repeat request.
- Matching rules, false positives and missed matches must be documented and tested.

**Proposed duplicate-candidates response (HTTP 200):**

    GET /api/requests/12/duplicate-candidates
    {
      "request_id": 12,
      "candidate_request_ids": [18, 27]
    }

Return `"candidate_request_ids": []` when no candidates exist. Only request IDs are returned: never include resident names, telephone numbers, locations or matching personal fields in this response. Staff must use the authorised support-request UI to review any details necessary for a decision.

Proposed review request:

    POST /api/requests/12/duplicate-reviews
    {"candidate_request_id": 18, "decision": "rejected"}

The exact matching thresholds and review response schema will be finalised when Jude's fields are available.

## 12. Export and reporting (D12, planned)

GET /api/reports/summary accepts format=json or format=csv, returning **aggregated** request and booking counts. Use database aggregation and enforce staff authorisation.

Do not export resident names, telephone numbers, descriptions or other identifying details. Handle empty datasets and invalid format values. Detailed fields and example output will be finalised during implementation.

## 13. AI approval integration — Andre

**Planned; not yet implemented. Transaction integration is a required follow-up:** `BookingService` currently starts and completes its own transaction. Before Andre integrates atomic AI approval, transaction ownership must allow the approval, booking and audit changes to succeed or fail together. Calling the present service inside an independently managed approval transaction does not supply that guarantee. Agree and implement that boundary before adding approval; Transaction ownership has not yet been refactored.

Andre owns AI suggestions and staff approval. AI suggestions **cannot confirm bookings without human approval**.

**Proposed AI endpoints (staff-authorised, with details owned by Andre):**

| Method | Path | Purpose |
| --- | --- | --- |
| GET | /api/ai/suggestions | List suggestions available for staff review |
| POST | /api/ai/suggestions | Create/store a proposed suggestion in `pending` state |
| POST | /api/ai/suggestions/{id}/approve | Staff approves a pending suggestion |
| POST | /api/ai/suggestions/{id}/reject | Staff rejects a pending suggestion |

- A suggestion starts as `pending`; only authorised staff may approve or reject it. Andre will supply detailed request/response schemas, including whether a suggestion proposes a booking, in a follow-up change for review.
- For an approval requiring a booking, call the **same shared `BookingService` in-process** that manual bookings use. Do **not** write booking records directly, create an alternative capacity rule or bypass staff authentication.
- **Revalidate centre capacity and open status at approval time** inside the booking transaction. If the centre is full or closed, respond with **409 Conflict** and `centre_full` or `centre_closed`; **leave the suggestion `pending`**, create no booking and record no success audit event. This allows staff to reconsider or reject the suggestion.
- A successful approval and its booking/audit changes must be consistent and atomic. The audit event records **`suggestion_id` and the authenticated approving `staff_user_id`**. Rejections are also audited using the shared mechanism, without personal data.
- An approval/rejection of a suggestion that is no longer pending returns **409** with `suggestion_not_pending`; retries must not create duplicate bookings or approval events.
- **AI failure, unavailability or timeout must never block manual staff bookings.** The manual booking path uses `BookingService` independently of the AI provider.
- Enforce the Section 3 rule: **never send residents' personal data or secrets to AI**.

Andre owns implementation of these endpoints and their detailed payloads. The team should review the schema before implementation.

## 14. Testing, reviews and CI (D11/D13)

**Current checks:**

- `python -m pytest -q` runs Flask API, validation, permissions, constraints, cancellation and concurrency tests using isolated SQLite data. It also tests token generation with fictional user/group objects and Flask verification of a Django-issued token.
- `python frontend/manage.py test config.tests config.tests_integration -v 1` runs the separate Django suite with test users, groups, sessions and templates. Flask responses are mocked: these are not browser tests or live HTTP tests between servers.
- Run `python frontend/manage.py check` and `git diff --check`; inspect untracked files separately. Pytest alone is not the full project test suite.
- ID regressions are grouped in `tests/test_booking_id_validation.py`, including the SQLite boundary, long query IDs, leading zeroes and unchanged data after invalid writes. The existing concurrent booking test uses separate SQLite connections to check that the last place cannot be allocated twice.

**Retained later verification requirements:**

- Audit implementation must test rollback, audit consistency and idempotent cancellation without duplicate audit events.
- Jude tests the eventual Django-to-Flask workflows; Andre tests AI approval integration, pending-state behaviour after 409 conflicts, exclusion of personal data from AI input and manual bookings during AI failure/time-outs.
- Mateusz tests later audit, closure, reassignment, duplicate-detection and reporting functionality when implemented. Existing tests do not verify these planned features.
- Use feature branches and peer review under `docs/collaboration.md`. Record only actual commands and observed results, not reconstructed test-first evidence.
- US14 may later add GitHub Actions. No GitHub Actions workflow is implemented yet, and tests must not rely on private API credentials.

## 15. Open points for team review

1. Jude: confirm the request ID and proposed resident field names in the support request model/form.

2. Jude and Andre: use the implemented authentication contract in Section 8, and agree any additional permissions for support requests and AI operations. Local administrators provision the documented groups and accounts.

3. Andre: provide detailed request/response schemas for the Section 13 AI endpoints. Agree transaction ownership so approval, the shared booking service and auditing can commit or roll back together before integration.

4. All: agree ownership and a versioned migration mechanism for the Flask business database. `CREATE TABLE IF NOT EXISTS` does not alter existing schemas; Django authentication migrations do not migrate Flask tables.

5. All: check closure and reassignment against Francis's detailed change request.
