# HeatShield — API Integration Contract

**Version:** 0.2 (revised after Andre's review; pending approval)  
**Owner:** Mateusz  
**Module:** COM6402 Agile Programming  

## 1. Architecture and ownership

- **Django (Jude):** Staff-facing interface, support request pages, booking forms and dashboard.
- **Flask API (shared codebase):** Jude builds the support request API, Mateusz builds booking and related operations, and Andre builds AI suggestion/approval operations.
- **SQLite:** Flask-owned application data for support requests, centres, bookings and audit records.
- **Integration:** Django communicates with Flask via HTTP and JSON. Django must not write booking records directly.
- **Authentication:** Django's built-in staff authentication, with signed, short-lived tokens for server-to-server calls to Flask. Exact claims, token signing and account-setup ownership need team confirmation.

**Local API base URL (proposed):** http://127.0.0.1:5000/api

## 2. Mateusz's API endpoints

| Method | Path | Purpose | Story |
| --- | --- | --- | --- |
| GET | /api/health | Flask health check | US04c |
| GET | /api/centres | Centre capacity, open status and availability | US04c |
| GET | /api/bookings | List bookings and filter by request or centre | US04c |
| GET | /api/bookings/{id} | Retrieve one booking | US04c |
| POST | /api/bookings | Create an authorised booking | US04c/US04d |
| PATCH | /api/bookings/{id} | Update status, including cancellation | US04c |
| POST | /api/centres/{id}/close | Close a centre and flag affected bookings | US04e |
| POST | /api/bookings/{id}/reassign | Move an existing booking to a new centre | US04f |
| GET | /api/requests/{id}/duplicate-candidates | Suggest possible duplicate requests | US11 |
| POST | /api/requests/{id}/duplicate-reviews | Record an authorised staff review | US11 |
| GET | /api/reports/summary?format=json | Aggregated operational statistics as JSON | US15 |
| GET | /api/reports/summary?format=csv | Aggregated operational statistics as CSV | US15 |

The closure and reassignment contract must be checked against Francis's detailed change request before implementation. Some features are optional enhancements and may not be completed in the first increment.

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

Implemented by Jude in the Flask API. Fields, rules and values below are proposals for team confirmation (see the points at the end of this subsection). Examples use fictional residents.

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

**Access control — currently unauthenticated:** `POST /api/requests` has **no authentication yet**. Section 7 requires staff authorisation for mutation endpoints and Trello US06a assigns protection of the support request operations to Jude, so this endpoint **must be protected under US06a before the integrated staff workflow is considered complete**. US04a deliberately does not add its own authentication scheme, and the endpoint does not accept a client-supplied staff identity. Once the shared mechanism from Section 8 is agreed, the endpoint should take the staff identity from the authenticated session or token only. Until then, it must not be exposed beyond local development and testing.

#### Shared Flask SQLite database

`DATABASE` (Flask config key) and `get_db()` in `backend/heatshield_api/db.py` are intended as the single shared SQLite foundation for the Flask API, not only for support requests:

- `create_app()` sets `DATABASE` (default `instance/heatshield.sqlite3`; tests override it with a temporary file) and calls `init_db()`.
- `get_db()` returns one connection per request, with `sqlite3.Row` rows, and `close_db()` closes it when the request ends. Every blueprint, including bookings, centres and audit code, should call `get_db()` instead of opening its own connection.
- Tables are created in `init_db()` from the `SCHEMA` string using `CREATE TABLE IF NOT EXISTS`. Currently only `support_requests` exists. Other tables (for example `cooling_centres`, `bookings`, `audit_logs`) should be added to that same schema by the story that needs them, so that setup is not duplicated.
- Foreign keys such as `bookings.request_id` refer to `support_requests.id`. SQLite does not enforce foreign keys until `PRAGMA foreign_keys = ON` is executed on each connection. `get_db()` does not do this yet, so whoever adds the first foreign key must add it (or agree to enforce the check in application code).
- There is no migration tool. `IF NOT EXISTS` creates missing tables but does not alter existing ones, so changing an existing table's columns needs an agreed approach (see the open points below and Section 15, point 4).

**Not yet implemented in US04a:** updating requests (US04b), listing/filtering (US05) and duplicate detection (US11). Status currently has only the value `open`; US04b will define the full status list.

#### Field values: rationale and status of agreement

Trello US04a only says "such as status, priority, area filtering", and US05 requires filters for category, status, operational priority and area. Neither Trello nor Section 3 defines the values, so the values below are **proposals, not agreed decisions**.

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
      "created_at": "2026-11-23T10:30:00Z",
      "updated_at": "2026-11-23T10:30:00Z"
    }

**Rules:**
- One active booking reserves one place for the single simulated heatwave session.
- The linked support request must exist and be for cooling_space assistance.
- The destination centre must exist, be open, and have free capacity.
- A support request can have at most one active booking.
- Client input never determines the authenticated staff identity.
- A shared BookingService performs business validation for both manual and staff-approved AI bookings.
- Check capacity inside a SQLite write transaction (planned BEGIN IMMEDIATE); use rollback for any failure. Test simultaneous competing bookings rather than assuming transactions alone prevent races.
- Record successful changes with a shared audit mechanism within the same transaction.

## 6. View, update and filter bookings

- GET /api/bookings — list bookings. Proposed optional query parameters: request_id, centre_id and needs_reassignment (true/false).
- GET /api/bookings/{id} — retrieve one booking.
- PATCH /api/bookings/{id} — status updates, initially cancellation using:

      {"status": "cancelled"}

Cancellation releases capacity while preserving booking history. Moving a booking between centres uses the dedicated reassignment operation, not PATCH.

**Idempotent cancellation:** The first successful `PATCH /api/bookings/{id}` with `{"status":"cancelled"}` returns **200 OK** with the updated booking and creates one `booking.cancelled` audit event. Repeating the same cancellation on a booking already cancelled also returns **200 OK** with its current representation, but **must not** change the timestamps, consume capacity or write another success audit event. Invalid state changes other than this no-op remain subject to validation.

## 7. Errors and access control

Standard error JSON:

    {
      "error": {
        "code": "centre_full",
        "message": "No places are available at this centre."
      }
    }

| HTTP | Example |
| --- | --- |
| 400 | Missing or invalid request fields |
| 401 | Missing, invalid or expired credentials |
| 403 | Authenticated staff member lacks permission |
| 404 | Referenced support request, centre or booking does not exist |
| 409 | Centre full/closed; duplicate active booking; invalid reassignment |
| 500 | Unexpected server-side error (without exposing sensitive details) |

**Stable machine-readable `error.code` values** (clients must inspect the code as well as the HTTP status):

| HTTP | `error.code` | Meaning |
| --- | --- | --- |
| 400 | `invalid_request` | Missing, malformed or invalid request fields |
| 401 | `unauthenticated` | No valid staff authentication |
| 403 | `forbidden` | Staff member lacks permission |
| 404 | `request_not_found` | Support request does not exist |
| 404 | `centre_not_found` | Cooling centre does not exist |
| 404 | `booking_not_found` | Booking does not exist |
| 404 | `suggestion_not_found` | AI suggestion does not exist |
| 409 | `centre_full` | No bookable capacity at the selected centre |
| 409 | `centre_closed` | Selected centre is not open for bookings |
| 409 | `duplicate_active_booking` | Support request already has an active booking |
| 409 | `request_not_cooling_space` | Support request is not eligible for cooling-space booking |
| 409 | `invalid_reassignment` | Booking cannot be moved to that centre or in its current state |
| 409 | `suggestion_not_pending` | AI suggestion has already been approved or rejected |

All endpoints must return the same JSON error envelope; avoid exposing personal details, tokens or internal database errors in `message`. The `409` codes let Django and Andre's AI workflow distinguish capacity conflicts from other business-rule conflicts.

All mutation endpoints require authorised staff. Health checking may remain public. Other read endpoints require staff access under the agreed permissions policy. On failure, records and centre capacity must remain unchanged, with no misleading success audit event.

## 8. Authentication integration (D06)

**Proposed flow:**
1. Staff sign in using Django's built-in authentication.
2. Django makes a server-side Flask request with a short-lived signed Bearer token.
3. Flask verifies signature, expiry, audience and permissions before modifying business data.
4. Audit events use the verified staff identity, never a supplied staff_id field.

Django Admin can create fictional staff accounts; a public registration page is not required.

Mateusz has offered to set up the shared Django authentication foundation and Flask verification to reduce Jude's workload. **The team must confirm this ownership split.** Jude protects his Django pages; Andre protects AI approval operations. Do not share signing secrets through the browser or commit them to GitHub.

## 9. Audit mechanism (D07)

Mateusz will implement a shared Flask audit function and SQLite audit_logs table. Each event will contain:

- action (e.g. booking.created, booking.cancelled, booking.reassigned, centre.closed)
- entity_type and entity_id
- verified staff_user_id
- server-generated UTC created_at
- relevant non-sensitive details (for example, the previous/new centre IDs, or an AI `suggestion_id`)

For an AI approval/rejection, use the existing **verified `staff_user_id`** and include the `suggestion_id` in non-sensitive audit details; never accept an approving staff ID supplied by an AI model or client.

Audit records are append-only through normal application operations. Save the business change and its audit event atomically. Jude can call the same function for support request status changes; Andre can call it for AI approval/rejection events.

## 10. Centre closure and reassignment (D08/D09)

**POST /api/centres/{id}/close:** Require authorised staff, close an existing centre, flag affected active bookings with needs_reassignment=true, preserve booking records, prevent new bookings and audit the action. Repeated closure should not create duplicate success audit events.

**GET /api/bookings?needs_reassignment=true:** Provide affected bookings to Jude's interface.

**POST /api/bookings/{id}/reassign** request:

    {"new_centre_id": 2}

Validate that the existing booking is eligible and active, and the destination centre is open with free capacity. Update the **existing** booking ID, clear the reassignment flag, recalculate availability and audit old/new centre IDs, all within one transaction. Failed reassignments leave the original booking unchanged.

**Important:** Final behaviour is provisional until the detailed Product Owner centre-closure change request is reviewed. Automatic reassignment is out of scope.

## 11. Duplicate detection (D10)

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

## 12. Export and reporting (D12)

GET /api/reports/summary accepts format=json or format=csv, returning **aggregated** request and booking counts. Use database aggregation and enforce staff authorisation.

Do not export resident names, telephone numbers, descriptions or other identifying details. Handle empty datasets and invalid format values. Detailed fields and example output will be finalised during implementation.

## 13. AI approval integration — Andre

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

- Use pytest with isolated SQLite test data for repeatable unit/API tests.
- Verify successful creation, idempotent cancellation (including no duplicate audit event), capacity, stable error codes, validation errors, permissions, rollback and audit consistency.
- Include a concurrent booking test using **separate SQLite connections** to prove the last place cannot be allocated twice.
- Jude tests Django-to-Flask integration and user-facing error codes; Andre tests AI approval integration, pending-state behaviour after 409 conflicts, absence of personal data in AI inputs, and manual-booking availability during AI failure/timeouts.
- Mateusz tests his booking, security, audit, centre-closure, reassignment, duplicate-detection and reporting functionality.
- Use feature branches and Pull Requests under docs/collaboration.md; have a teammate review changes.
- Once the essential tests are available, US14 may add a GitHub Actions Pull Request workflow. Tests must not rely on private API credentials.

## 15. Open points for team review

1. Jude: confirm the request ID and proposed resident field names in the support request model/form.
2. Jude and Andre: confirm who will configure Django authentication and the signed-token claims/permissions.
3. Andre: provide detailed request/response schemas for the Section 13 AI endpoints in a follow-up change and confirm approval runs through the shared `BookingService`.
4. All: confirm who owns business-database migrations and how the Django and Flask components share the project setup.
5. All: check closure and reassignment against Francis's detailed change request.


