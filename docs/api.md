# HeatShield — API Integration Contract

**Contract baseline:** 0.2

**Owner:** Mateusz

**Module:** COM6402 Agile Programming

## 1. Architecture and ownership

- **Django:** The current Django interface provides staff login/logout, a home page, request listing, location search and filtering, request details/status updates, centre availability and a cooling-space booking form. Booking cancellation, centre closure/reassignment, duplicate-review and reporting controls remain separate frontend work.
- **Flask API (shared codebase):** Jude implements support-request creation, updates, search and filtering. Mateusz implements booking and related access control, and Andre owns the planned AI suggestion/approval operations.
- **SQLite:** One Flask-owned business database contains `support_requests`, `cooling_centres`, `bookings`, append-only `audit_logs` and immutable `duplicate_reviews`. Django keeps authentication, groups and sessions in its separate database.
- **Integration:** Django calls Flask using authenticated HTTP/JSON and must not write business records directly. `config.flask_client.get_cooling_centres()` supplies centre availability; `config.api` lists/filters requests, updates statuses, retrieves active booking IDs and creates bookings with booking-scoped JWT permissions. Django's request-detail page still fetches the list rather than using the protected single-request API.
- **Authentication:** The current implementation provides Django staff authentication and short-lived signed API tokens with the claims and permissions in Section 8.

**Local API base URL:** `http://127.0.0.1:5000/api`. Django's optional `HEATSHIELD_FLASK_API_URL` stores only the server address, defaulting to `http://127.0.0.1:5000`; each client appends its API endpoint path.

The configured base URL must be absolute HTTP or HTTPS, with a valid hostname and port, ASCII/IDNA hostnames and percent-encoded paths. Credentials, control characters, query strings and fragments are rejected before generating a token. Non-loopback destinations require HTTPS; HTTP is allowed only for exact `localhost` and literal loopback IP addresses such as `127.0.0.1` and `::1`. Hostnames are not resolved to decide this exception. Any base-path prefix is retained when appending endpoint paths.

## 2. API endpoints and implementation status

### Implemented endpoints

| Method | Path | Purpose | Permission |
| --- | --- | --- | --- |
| GET | `/api/health` | Health check | Public |
| POST | `/api/requests` | Create a support request (US04a) | `requests:write` |
| PATCH | `/api/requests/{id}` | Update a support request (US04b) | `requests:write` |
| GET | `/api/requests` | List, search and filter requests (US05) | `requests:read` |
| GET | `/api/requests/{id}` | Retrieve the existing request representation | `requests:read` |
| GET | `/api/requests/{id}/duplicate-candidates` | Pending exact possible matches (US11) | `requests:read` |
| GET | `/api/requests/{id}/duplicate-reviews` | Current and historical decisions (US11) | `requests:read` |
| POST | `/api/requests/{id}/duplicate-reviews` | Record an immutable decision (US11) | `requests:write` |
| GET | `/api/centres` | Capacity, open status and availability | `bookings:read` |
| GET | `/api/bookings` | List and filter bookings | `bookings:read` |
| GET | `/api/bookings/{id}` | Retrieve one booking | `bookings:read` |
| POST | `/api/bookings` | Create a booking (US04c/US04d) | `bookings:write` |
| PATCH | `/api/bookings/{id}` | Cancel a booking | `bookings:write` |
| POST | `/api/centres/{id}/close` | Close a centre and flag active bookings (US04e) | `bookings:write` |
| POST | `/api/bookings/{id}/reassign` | Manually move a flagged booking (US04f) | `bookings:write` |
| GET | `/api/reports/summary` | Current JSON totals, or CSV with `?format=csv` (US15) | Both `requests:read` and `bookings:read` |

Jude's request endpoints are described in Sections 3.1 to 3.3. They use the existing Flask staff verifier with request-specific permissions, enforce the request/booking rules below and audit actual updates with verified staff identity.

Duplicate-review and report contracts are in Sections 11 and 12. AI workflows and future frontend integration remain separate. The closure/reassignment baseline is in Section 10; Francis's separate detailed change request has not been supplied and still needs reconciliation when available.

### OpenAPI contract and local documentation

[openapi.json](openapi.json) is the OpenAPI 3.0.3 specification for the 16 implemented method/path operations above. It documents request/response schemas, fictional examples, permissions and error statuses. Planned AI endpoints are excluded. The [architecture overview](architecture.md) describes the actual application and database boundaries.

Swagger UI is available at `/api/docs/`, with the specification at `/api/openapi.json`, only when `HEATSHIELD_API_DOCS=1` and Flask is in debug or testing mode. Both documentation routes return 404 otherwise, including when the flag is set without debug/testing. To opt in locally from the repository root:

```powershell
$env:HEATSHIELD_API_DOCS = "1"
python -m flask --app backend.heatshield_api:create_app run --debug --host 127.0.0.1 --port 5000
```

Open `http://127.0.0.1:5000/api/docs/`. This is read-only documentation: request execution and credential entry are disabled, no tokens or secrets are embedded, and no external validation service receives the specification. Existing API authentication still applies to direct API calls. Pinned Swagger UI assets are loaded from a CDN, so rendering the UI needs internet access; the JSON specification remains available locally. The documentation routes are tooling, separate from the 16 business/health operations in the contract.

The documentation routes do not read or change business records. Starting Flask still runs its existing database initialization and migrations; use the normal fictional local development setup. Do not enable Flask debug mode for a deployed service. Unset `HEATSHIELD_API_DOCS` to turn off the documentation opt-in.

The existing `requirements.txt` includes the pinned OpenAPI validator as a test/quality tool; serving documentation does not import it. After installing the project requirements, validate the contract locally with:

```powershell
python -m openapi_spec_validator docs/openapi.json
```

## 3. Support request fields required from Jude

A booking references an existing support request through its integer **request_id**. The support request has an integer primary key **id**.

The duplicate-detection workflow uses these existing support-request fields, together with category, eligible status and the stored update version:

| Field | Meaning |
| --- | --- |
| id | Unique support request ID |
| resident_name | Resident's full name |
| phone_number | Contact telephone number |
| town_city | Town or city |
| category | Assistance category (including cooling_space) |

Jude owns the request model, API and interface, including status, priority and filtering. These resident fields are present in the Flask model and displayed to authorised staff in the integrated request interface. Additional creation/editing forms remain separate work. The booking table does **not** duplicate these personal details.

**Privacy (mandatory):** Use fictional residents in tests and demonstrations. Restrict access to residents' personal details. **Never include personal data, API keys or other secrets in AI prompts, AI input/context or source repositories.** In particular, `resident_name`, `phone_number`, identifying location details, personal descriptions and other identifying fields must **never** be sent to the AI. Provide only the minimum non-personal structured information needed for a suggestion. Do not include personal details in audit events or aggregated exports. Andre's AI integration must enforce this exclusion before any AI call.

### 3.1 Create support request — POST /api/requests (US04a)

Implemented by Jude in the Flask API. The fields and validation below describe the current code; the wider agreement of these values with the Django forms remains subject to the review points at the end of this subsection. Examples use fictional residents.

**Required fields** (all text, whitespace trimmed, 1-100 characters; NUL characters are rejected):

| Field | Rules |
| --- | --- |
| resident_name | Not blank |
| phone_number | Optional leading `+`, then digits, spaces, `()` and `-`; must contain 7 to 15 actual digits (so `-------` is rejected) |
| town_city | Not blank |
| area | Not blank; neighbourhood or ward used for area filtering |
| category | `cooling_space`, `welfare_visit` or `practical_assistance` |

**Optional field:** `priority` — `low`, `medium` (default), `high` or `urgent`.

**Set by the server (rejected with 400 if sent on creation):** `id`, `status` (starts as `open`; changed later with 3.2), `created_at`, `updated_at`. Any other unknown field is also rejected. The returned `id` is the integer later used as `request_id` by bookings.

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
      "created_at": "2026-11-20T10:00:00.000Z",
      "updated_at": "2026-11-20T10:00:00.000Z"
    }

New support-request timestamps use UTC ISO 8601 with millisecond precision. A genuine update produces an `updated_at` strictly later than the previous value; `created_at` never changes.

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

**Access control (US06a):** `GET /api/requests` requires `requests:read`; `POST /api/requests` and `PATCH /api/requests/{id}` require `requests:write`. The existing verifier checks the signed Django token before the route reads or changes resident data. Missing, invalid or expired tokens return 401 `unauthenticated`; valid tokens without the required permission return 403 `forbidden`. Section 8 defines the request groups and their permissions. Booking permissions alone do not grant request access. None of these endpoints accepts a client-supplied staff identity; fields such as `staff_id` or `updated_by` are rejected as unknown. The verified subject in `g.staff_user_id` supplies the shared audit helper's actor.

**Audit logging (US06b):** actual request updates use the shared audit function and table in Section 9. Status changes record the old/new status, verified staff identity and server timestamp. Request creation is not audited. See Section 3.2 for update privacy and transaction behaviour.

**Status values and booking eligibility:** requests accept `open`, `in_progress`, `resolved` and `cancelled`. New bookings require `open` or `in_progress`. A request with an active booking cannot change to `resolved` or `cancelled` until that booking is cancelled. Section 3.2 defines these implemented consistency rules; broader lifecycle restrictions, such as whether a cancelled request may be reopened, remain a separate team decision.

#### Shared Flask SQLite database

`DATABASE` and `get_db()` in `backend/heatshield_api/db.py` provide the shared business database for Flask:

- `create_app()` sets `DATABASE` (normally `instance/heatshield.sqlite3`), accepts a temporary path in test configuration, and calls `init_db()`.
- `get_db()` opens one connection per Flask application context, uses `sqlite3.Row`, enables `PRAGMA foreign_keys = ON`, and registers the deterministic `heatshield_casefold` function on that connection. The function uses Unicode NFC normalisation and case folding for request search/filtering. `close_db()` closes the connection at context teardown. Routes and `BookingService` use this shared connection rather than separate business databases.
- `init_db()` first rejects unsupported newer database versions, then creates missing base tables and applies pending versioned migrations. Current tables are:

| Table | Current fields and constraints |
| --- | --- |
| `support_requests` | Integer autoincrement `id`; resident name, phone, town/city, area, category, status, priority and UTC timestamps. Category is constrained to the three values above. Jude owns this request model. |
| `cooling_centres` | Integer `id`, nonblank `name`, nonnegative `capacity`, and `is_open` constrained to 0 or 1. |
| `bookings` | Integer `id`, required `request_id` and `centre_id` foreign keys, `status` (`active` or `cancelled`), `needs_reassignment` (0 or 1), and UTC `created_at`/`updated_at`. |
| `audit_logs` | Integer `id`, action, entity type/ID, verified staff ID, UTC timestamp and permitted before/after JSON. Update/delete triggers protect existing records. |
| `duplicate_reviews` | Integer `id`, canonical lower/higher request foreign keys and their corresponding exact versions, accepted/rejected decision, verified staff ID and UTC decision time. The pair/version tuple is unique; update/delete triggers preserve history. |

The foreign keys link bookings to existing support requests and centres. The partial unique index `idx_bookings_one_active_per_request` on `bookings(request_id) WHERE status = 'active'` prevents a request from having two active bookings, including direct database writes. A cancelled booking remains in history and does not prevent a later active booking.

**Transaction behaviour:** `BookingService.create_booking()` and `cancel_booking()` issue `BEGIN IMMEDIATE` before reading and changing booking data. Creation checks request category and status, centre state, duplicate active bookings and capacity while holding the write transaction, then inserts and commits. Request PATCH uses the same write-lock strategy to re-read the current request, check active bookings and save compatible changes atomically. This serialises booking creation against category/status updates in either operation order. Errors trigger rollback and are re-raised; unrelated failures are not hidden. Cancellation commits its status change, or rolls back the no-op transaction if the booking was already cancelled. The booking service owns its transaction; atomic AI approval is a follow-up requirement in Section 13.

**Schema versioning:** Flask uses `PRAGMA user_version`. Migration v1 remains unchanged and supplies audit storage; v2 adds `duplicate_reviews`, canonical pair/version uniqueness, foreign keys and immutable-history triggers. Startup validates the version before the base `executescript()` call, which can implicitly commit a transaction. Migrations recheck under `BEGIN IMMEDIATE`, execute individual statements and commit schema/version together. A failed pending migration rolls back all pending migrations. Fresh databases reach v2; upgrading v1 preserves requests, bookings and audit history; repeat startup preserves reviews. Unsupported future versions are rejected before base-schema changes. Django migrations affect only its separate authentication database.

**Implemented:** request creation, updates, listing/detail, search/filtering, staff access control, auditing, request/booking consistency, exact possible-duplicate reviews and aggregate reporting. AI workflows and the wider Django interface remain separate work.

#### Field values: rationale and status of agreement

The request routes currently implement the values below. The earlier contract recorded them as **proposals for wider team agreement**, because Trello US04a does not prescribe the values and US05 needs category, status, operational priority and area filters. The booking eligibility and active-booking guards are now agreed and implemented. The remaining field/form and broader lifecycle decisions are identified in the final column.

| Field | Current value(s) | Rationale | Remaining decisions |
| --- | --- | --- | --- |
| `town_city` | free text | Required by Section 3 for duplicate detection and identifies the resident's town or city | Already requested by Section 3 |
| `area` | free text, required | US05 needs an area filter, and `town_city` alone is too coarse for a large town or city. It describes the neighbourhood or operational area | Whether `area` should be required (not in Section 3), and whether it should become a fixed list |
| `category` | `cooling_space`, `welfare_visit`, `practical_assistance` | Names match the three Trello categories; `cooling_space` is the identifier the contract already uses for bookings | Whether the other two identifiers suit the Django forms |
| `priority` | `low`, `medium` (default), `high`, `urgent` | A simple ordered scale for operational priority; US05 filters on it | Whether these values and the default suit Django forms and the booking flow |
| `status` | `open` (set on creation), `in_progress`, `resolved`, `cancelled` | Trello US04b says welfare visits and practical assistance only need status tracking. Booking creation accepts only `open` or `in_progress`; an active booking blocks a change to `resolved` or `cancelled` | Broader lifecycle restrictions, such as whether a cancelled request may be reopened |

Mateusz's review asked about `area` and the category and priority values specifically. Django forms and the booking flow should treat these values as provisional until confirmed.

**Other points for confirmation:** the route `POST /api/requests`; the additional `fields` object in 400 responses; and database migration ownership (Section 15, point 4). The update and search decisions are listed at the end of 3.3.

### 3.2 Update support request — PATCH /api/requests/{id} (US04b)

Partially updates one existing request. Send only the fields to change. Examples use fictional residents.

**Accepted fields:** `resident_name`, `phone_number`, `town_city`, `area`, `category`, `priority` and `status`, all with the same rules as 3.1. `status` must be one of `open`, `in_progress`, `resolved` or `cancelled`; active-booking restrictions apply as described below.

**Never accepted:** `id`, `created_at`, `updated_at` and anything else not listed, including any staff identity such as `staff_id` or `updated_by`. These are rejected with 400.

**Behaviour:**

- The request must exist, otherwise **404** `request_not_found`. PATCH uses the shared positive SQLite ID parser: ASCII decimal IDs from 1 to 9223372036854775807, including leading zeroes, are accepted. Invalid or out-of-range PATCH IDs retain this same 404 response; the detail/duplicate endpoints use 400 `invalid_request` for invalid IDs as described in Section 11.
- All submitted fields are validated together. If any value is invalid, **nothing is changed**.
- If an active booking exists, changing `category` away from `cooling_space` or changing `status` to `resolved` or `cancelled` returns **409** `active_booking_conflict`, with a message instructing staff to cancel the booking first. The entire update is rejected: no other submitted fields, request timestamps, booking records or capacity change. Cancelled booking history does not block these changes.
- Only genuine changes are saved. `id` and `created_at` never change; `updated_at` changes only when at least one value actually changed, and then it is always strictly later than the previous value (even for an edit made in the same instant as creation). Repeating an identical update returns 200 and leaves the record, including `updated_at`, untouched.
- Request versions compare actual aware UTC datetimes, not timestamp strings. Genuine edits produce canonical UTC milliseconds ending in `Z`, advancing to the next representable millisecond if necessary. Legacy whole-second, microsecond and offset ISO values are supported; historical naive ISO values are interpreted as UTC. No-op, rejected and rolled-back edits retain their exact stored version.
- The read used for comparison, active-booking check, timestamp calculation and write are serialised in a SQLite `BEGIN IMMEDIATE` transaction. The current row is re-read after acquiring the write lock, so concurrent updates calculate `updated_at` from the latest committed version, and booking creation cannot slip between the guard and the update.
- The response is the complete updated request, so the new values can be checked immediately. They can also be retrieved later with `GET /api/requests`.

Example request to `PATCH /api/requests/1`:

    {
      "status": "in_progress",
      "priority": "urgent"
    }

Success — **200 OK**:

    {
      "id": 1,
      "resident_name": "Test Resident",
      "phone_number": "07700 900123",
      "town_city": "Bolton",
      "area": "Town Centre",
      "category": "cooling_space",
      "status": "in_progress",
      "priority": "urgent",
      "created_at": "2026-11-20T10:00:00.000Z",
      "updated_at": "2026-11-21T09:30:00.250Z"
    }

Errors:

| HTTP | `error.code` | Cause |
| --- | --- | --- |
| 400 | `invalid_request` | Body missing, malformed, not a JSON object or empty `{}`; or an invalid value (`fields` names the field, e.g. `"status": "Must be one of: open, in_progress, resolved, cancelled."`, `"phone_number": "Must be a valid phone number with 7 to 15 digits."`) |
| 404 | `request_not_found` | No request with that id |
| 409 | `active_booking_conflict` | An active booking must be cancelled before changing category away from `cooling_space` or status to `resolved` or `cancelled` |

    {
      "error": {
        "code": "request_not_found",
        "message": "Support request not found."
      }
    }

**Staff authorisation (US06a):** updates require `requests:write` through the existing shared verifier. Missing or invalid credentials return 401 `unauthenticated`; valid tokens without write permission return 403 `forbidden`, before update validation.

**Audit logging (Section 9, US06b):** the locked current row supplies the before-values. A real status change creates one `request.status_changed` event. Other changed fields create one `request.updated` event: changed category/priority values are permitted; resident name, phone, town/city and area are represented only by a sorted, duplicate-free `changed_fields` list. Private-only changes use `before=null` and `after={"changed_fields": [...]}`. Mixed safe/private updates include safe before/after values and the private field names in the after-state. `updated_at` is never included in audit details. A combined status/other edit produces both events inside the same request transaction. Any audit failure rolls back the request, timestamp and earlier event. No-op, invalid, forbidden, missing-record and active-booking-conflict outcomes create no success event. This implements staff attribution and a server timestamp for actual status changes.

**Implemented request/booking consistency:**

- New bookings require category `cooling_space` and status `open` or `in_progress`. `BookingService` checks the current request inside its existing `BEGIN IMMEDIATE` transaction, including when called directly. A different category returns 409 `request_not_cooling_space`; an ineligible status returns 409 `request_not_bookable` before any booking is inserted.
- An active booking blocks the incompatible request changes described above with 409 `active_booking_conflict`. Staff must cancel the booking first, then update the request. Compatible changes, including `open` to `in_progress` and genuine no-op updates, retain their existing behaviour.
- Only active bookings block request changes. Cancelled records remain as history and do not block a later category or status change.
- Neither operation automatically changes the other record: changing a request never cancels a booking, and cancelling a booking never changes request status. Rejected operations leave request and booking data, timestamps and capacity unchanged.
- Both paths acquire the SQLite write lock before their consistency check. If an incompatible request update commits first, subsequent booking creation rejects the current category/status. If booking creation commits first, the incompatible request update finds the active booking and rejects it.

### 3.3 List, search and filter support requests — GET /api/requests (US05)

Returns the matching requests, ordered by `id`, in a wrapper object so the Django interface can read `count` and `results`. With no parameters it returns every request.

**Query parameters** (all optional; combine any of them, and all must match):

| Parameter | Behaviour |
| --- | --- |
| `q` | Search text. Unicode-aware, case-insensitive partial match against `town_city` and `area`, using NFC normalisation and Unicode case folding. **Resident names and phone numbers are not searchable** (see the privacy note below). `%` and `_` are treated as ordinary characters |
| `category` | Exact match: `cooling_space`, `welfare_visit` or `practical_assistance` |
| `status` | Exact match: `open`, `in_progress`, `resolved` or `cancelled` |
| `priority` | Exact match: `low`, `medium`, `high` or `urgent` |
| `area` | Exact match on the area, ignoring case with the same Unicode NFC normalisation and case folding as `q` |

Each parameter may be supplied once. Values are trimmed and must not be blank, contain a NUL character, or be longer than 100 characters. A NUL character returns **400** `invalid_request`; create and update validation also rejects NUL characters in stored text fields. Search and filter values are passed to SQLite as bound parameters, never built into the SQL text. A deterministic SQLite function backed by Python's standard-library NFC normalisation and `str.casefold()` provides the matching; no extra dependency is required. Matching is case-insensitive but not accent-insensitive: `DÔL` matches `dôl`, not `DOL`.

Example: `GET /api/requests?category=cooling_space&status=open&q=bolton`

Success — **200 OK**:

    {
      "count": 1,
      "results": [
        {
          "id": 1,
          "resident_name": "Test Resident",
          "phone_number": "07700 900123",
          "town_city": "Bolton",
          "area": "Town Centre",
          "category": "cooling_space",
          "status": "open",
          "priority": "high",
          "created_at": "2026-11-20T10:00:00.000Z",
          "updated_at": "2026-11-20T10:00:00.000Z"
        }
      ]
    }

When nothing matches, the response is still **200 OK** with `{"count": 0, "results": []}`.

Invalid parameters return **400** `invalid_request`, with every problem listed in `fields`:

    {
      "error": {
        "code": "invalid_request",
        "message": "Some search or filter parameters are invalid.",
        "fields": {
          "status": "Must be one of: open, in_progress, resolved, cancelled.",
          "nonsense": "This parameter is not accepted."
        }
      }
    }

An unknown area is not an error; it simply matches nothing. All listing, search and filter requests require `requests:read`, as described in Section 3.1.

**Privacy note:** `q` and `area` are sent in the URL, and URLs are commonly recorded in server, proxy and browser logs. The API code itself writes no log entries and never echoes submitted values in error messages, but Flask's development server logs each request line, including the query string. `q` is therefore limited to town/city and area; resident names and phone numbers are not searched. Results still include names and phone numbers, so the route requires the verified `requests:read` permission. Do not share development-server logs or include personal details in search URLs.

**Decisions for Mateusz and the team (all provisional until confirmed):**

1. Whether broader lifecycle restrictions are needed beyond the implemented booking rules (for example no reopening a cancelled request). No such additional transition restrictions are currently enforced.
2. Whether resident-name or phone-number lookup is needed, and if so, what privacy-safe approach the team agrees on (for example a request body instead of URL query parameters, plus appropriate access-log handling). Neither is searchable in the current implementation.
3. The current response wrapper (`count` and `results`) and `id` ordering. There is no pagination; agree any pagination requirement before the integrated Django list needs to handle larger datasets.
4. Any future audit requirements beyond the implemented privacy-safe update events in Section 9.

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
- The linked support request must exist, have category `cooling_space` and have status `open` or `in_progress`. A different category returns 409 `request_not_cooling_space`; any other status returns 409 `request_not_bookable`. The service checks status after category and before centre checks, inside its write transaction.
- The centre must exist, be open and have free capacity.
- A support request can have at most one active booking.
- The JSON object must contain exactly `request_id` and `centre_id`; client input never supplies the authenticated staff identity.
- `BookingService` checks the business rules inside `BEGIN IMMEDIATE`, commits successful changes and rolls back failures. The partial unique index gives a second database-level duplicate-active-booking check.
- Booking changes now include their audit events in the same transaction. Atomic AI approval integration remains later work: calling the transaction-owning booking service does not make an external approval and booking atomic together.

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

Cancellation changes `status` to `cancelled`, clears `needs_reassignment`, updates the timestamp and releases capacity while preserving the booking record. It does not change the linked request status. Staff can then update that request separately, including resolving/cancelling it or changing its category. Unknown valid IDs return 404. Invalid bodies return 400. Moving between centres uses the separate reassignment operation in Section 10.

New booking timestamps use UTC ISO 8601 with milliseconds and a trailing `Z`; creation sets both timestamps to the same value. The first cancellation compares the current time, truncated to milliseconds, with the stored `updated_at` as timezone-aware datetimes inside the existing write transaction. If the clock has not advanced far enough or has moved backwards, cancellation uses the next representable millisecond after the stored value. Legacy whole-second timestamps remain supported, and `created_at` is never rewritten.

**Idempotent cancellation:** The first valid cancellation returns **200** with the updated booking and records one `booking.cancelled` event in the same transaction. Repeating it returns **200** with the current representation without changing timestamps, capacity or audit history. Audit failure rolls back the cancellation. Booking creation similarly commits one `booking.created` event with its new booking.

## 7. Errors and access control

Implemented request and booking handlers use this error envelope. Request validation may also include the optional `fields` object shown in Section 3:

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
| 404 | `request_not_found` | Support request does not exist, or PATCH received an invalid request path ID |
| 404 | `centre_not_found` | Centre does not exist |
| 404 | `booking_not_found` | Booking does not exist |
| 409 | `centre_full` | No bookable capacity |
| 409 | `centre_closed` | Centre is closed |
| 409 | `duplicate_active_booking` | Request already has an active booking |
| 409 | `request_not_cooling_space` | Request has another assistance category |
| 409 | `request_not_bookable` | Request status is not `open` or `in_progress` when creating a booking |
| 409 | `active_booking_conflict` | Cancel the active booking before changing request category away from `cooling_space` or status to `resolved` or `cancelled` |
| 409 | `invalid_reassignment` | Booking is cancelled/unflagged, or the destination is its current centre |
| 409 | `duplicate_review_conflict` | The exact pair and versions already have the opposite immutable decision |
| 409 | `stale_review` | An unreviewed submission's expected versions no longer match current requests |
| 409 | `not_duplicate_candidate` | Current requests do not satisfy the exact candidate rules |
| 503 | `auth_unavailable` | Flask's API signing secret is not configured |

The 503 check occurs after a syntactically valid Bearer header is supplied; a missing header still returns 401. Authentication and permission decorators run before matched request and booking handlers validate input, so unauthenticated and under-permitted requests remain 401 and 403 respectively. Unexpected server failures are not broadly caught and disguised as input errors.

**Later error contracts retained:** `suggestion_not_found` (404) and `suggestion_not_pending` (409) belong to the later AI endpoints. Those features must use the same envelope. Unmatched/malformed paths keep existing routing responses.

The request, centre, booking, duplicate-review and reporting APIs require the permissions in Section 2. Health remains public. All protected endpoints use the same verifier; reports require both read permissions. Invalid operations leave records, timestamps, availability and audit history unchanged. Audit insert failures propagate after transaction rollback; they are not returned as success or disguised as validation errors.

## 8. Authentication integration (D06 / US06a)

### Current authentication flow

1. Staff sign in through Django's `/login/` using `AdminAuthenticationForm`. Only active staff can sign in through that form. Staff page decorators protect `/`, `/centres/`, `/requests/` and request detail pages. Request pages additionally require a request viewer/editor group.

2. `config.api_tokens.issue_api_token(user)` is the general issuer for the combined permissions granted by recognised request and booking groups. `issue_booking_token(user)` requires `bookings:read` and issues only booking permissions. `issue_request_token(user)` requires `requests:read` and issues only request permissions. All three share checks for an authenticated, active staff user with an ID, the explicit Django group mapping and JWT signing logic. They do not trust browser-supplied permissions.

3. `config.flask_client.get_cooling_centres()` continues to call `issue_booking_token(user)`. Staff without booking-read permission receive Django HTTP 403 before any outbound HTTP request, including staff who belong only to a request group. For authorised booking staff, the client sends a server-side `Authorization: Bearer <token>` request to Flask `/api/centres`, using a five-second HTTP timeout. Tokens and signing secrets are not rendered in browser HTML.

4. `config.api` uses `issue_request_token(user)` for request listing/filtering and status updates. Its booking list/create helpers use `issue_booking_token(user)`. Request viewers can read; editors also receive `requests:write`. Staff forms use CSRF protection, and Flask enforces the endpoint's write permission even for manually submitted forms.

5. Flask's `require_permission()` verifies the token and required permission, then places the verified subject in `g.staff_user_id` for that request. The shared audit helper uses that identity, never a client-supplied `staff_id`.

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

| Exact Django group | Permissions granted to the general issuer |
| --- | --- |
| `HeatShield Booking Viewers` | `bookings:read` |
| `HeatShield Booking Editors` | `bookings:read`, `bookings:write` |
| `HeatShield Request Viewers` | `requests:read` |
| `HeatShield Request Editors` | `requests:read`, `requests:write` |
| None of these groups | Token generation refused; Django returns 403 |

Editor membership takes precedence within each resource when both its groups are assigned. Staff may belong to request and booking groups together; `issue_api_token(user)` includes their combined permissions, with booking permissions followed by request permissions and no duplicates. Each compatibility wrapper includes only its resource's permissions. Request-editor membership never adds `bookings:write` to a booking viewer's token. Superusers also need the relevant groups; `is_superuser` does not bypass this mapping or Flask permission verification. Django rejects inactive/non-staff users for token generation. Missing Django signing configuration raises a configuration error from the issuer; it must be fixed in setup. Flask's missing signing configuration produces the 503 `auth_unavailable` response described above.

The two permission sets are independent. Booking-only staff cannot access the request interface. Request-only staff can use the request interface and receive request tokens without gaining centre or booking access. The Django cooling-centres page still requires booking access.

The Django centre client converts Flask HTTP/network/time-out failures, invalid JSON and a non-list centre response into a safe 503 page. The booking wrapper rejects staff without `bookings:read` locally with 403 before an API call, including members of only `HeatShield Request Viewers` or `HeatShield Request Editors` and staff with no recognised group. Opening `/centres/` for these accounts therefore returns the Django 403 response without sending a request-only token to Flask.

Both clients use their own urllib openers and reject HTTP 301, 302, 303, 307 and 308 redirects, including same-origin redirects and HTTPS-to-HTTP downgrades. Loopback HTTP connects directly regardless of environment proxies; HTTPS retains certificate checks and proxy support. Centre calls use a five-second timeout; request calls use `HEATSHIELD_API_TIMEOUT`, defaulting to five seconds. No process-wide opener or proxy setting is changed. The centre page maps invalid configuration and redirects to its generic 503 response. Request pages preserve Flask 400/401/403/404/409 errors, map network/configuration failures to 503, and invalid API responses or other HTTP errors (including redirects) to 502. Tokens and signing secrets are not exposed.

### Setup and ownership

The current implementation supplies the shared staff-login and API-token foundation as part of Mateusz's access-control and backend integration work, including protection of Jude's request endpoints. The local developer or deployment administrator creates users and the exact request/booking groups through Django Admin, as documented in [README.md](../README.md). The application does not automatically create accounts or provide public registration. Jude continues support-request frontend work, and Andre owns the future AI approval integration. Permissions for later AI operations still require agreement.

Keep signing secrets on the servers. Django's separate `DJANGO_SECRET_KEY` secures Django's own signed data. The existing Bootstrap templates, CSRF protection and POST logout remain in use.

## 9. Shared audit mechanism (D07 / US06b)

`record_audit_event(connection, *, action, entity_type, entity_id, before=None, after=None)` writes to the shared SQLite `audit_logs` table. It requires an authenticated Flask request, reads the verified `g.staff_user_id`, validates the action/entity and permitted fields, and generates a UTC millisecond timestamp. It requires the caller's active transaction and never commits or rolls back itself. Business operations own the transaction; an audit failure must roll back every change and event from that operation.

Each record contains `id`, `action`, `entity_type`, `entity_id`, `staff_user_id`, `created_at`, `before_json` and `after_json`. Audit rows are append-only through normal database operations: triggers reject updates and deletes. Records contain no submitted bodies, full business rows, tokens or private resident values.

| Implemented action | Entity type | Permitted change details |
| --- | --- | --- |
| `booking.created` | `booking` | No before-state; request ID, centre ID, active status and false reassignment flag after creation |
| `booking.cancelled` | `booking` | Previous/new status and reassignment flag |
| `booking.reassignment_required` | `booking` | Same centre ID in both states; actual boolean `false` to `true` for `needs_reassignment` |
| `booking.reassigned` | `booking` | Previous/new centre IDs; reassignment flag `true` to `false` |
| `centre.closed` | `cooling_centre` | `is_open` changes from `true` to `false` |
| `request.status_changed` | `support_request` | Previous/new status |
| `request.updated` | `support_request` | Only changed category/priority values and changed private field names |
| `duplicate.reviewed` | `duplicate_review` | No before-state; canonical request IDs and accepted/rejected decision only |

For request edits, private fields are `resident_name`, `phone_number`, `town_city` and `area`. Their values never enter audit payloads. Private-only updates use `before=null` and an after-state such as `{"changed_fields":["area","phone_number"]}`. Mixed safe/private edits retain only the changed safe before/after values, with sorted private field names in `after.changed_fields`. Status and other changes produce two events within the same transaction. Repeated/no-op or rejected operations produce no success events. Request creation is not audited.

The helper retains its existing AI action validation for future reuse. No AI endpoint or workflow is implemented here. Andre's future approval/rejection integration must use the verified staff identity and agreed non-sensitive entity/details, with one transaction for the decision, any booking and their events. Never pass a client/model-supplied actor or an entire AI payload to the writer.

## 10. Centre closure and manual reassignment (D08/D09 / US04e/US04f)

Both operations require `bookings:write`, use the shared JSON error envelope and validate positive integer IDs within the supported SQLite range (`1` through `9223372036854775807`). Body IDs must be JSON integers; booleans, strings, extra fields and out-of-range values are invalid.

### Close a centre — POST /api/centres/{id}/close

Accept no body or an empty JSON object `{}`. Malformed supplied JSON, a non-object body or additional fields returns 400 `invalid_request`. An unknown valid centre ID returns 404 `centre_not_found`.

Inside one `BEGIN IMMEDIATE` transaction, closure reads the centre, changes `is_open` to false and flags only its active bookings that are not already flagged. Each changed booking keeps its ID, request ID, centre ID, creation time and active status; only the flag and monotonic `updated_at` change. Cancelled history, other centres' bookings and already-flagged booking timestamps remain untouched.

The operation writes one `centre.closed` event and one `booking.reassignment_required` event per newly flagged booking using the same connection. Any audit failure, including a later booking event, rolls back the centre, every affected booking and all events from that closure.

Return **200** with the existing centre representation (`id`, `name`, `capacity`, boolean `is_open`, `available_places`). A closed centre reports zero available places and rejects new bookings with 409 `centre_closed`. Repeating closure returns its current representation with **200**, without changing booking timestamps or adding events.

Retrieve affected bookings using `GET /api/bookings?centre_id={id}&needs_reassignment=true` with `bookings:read`. Availability continues to be derived from active bookings, with no occupancy counter.

### Reassign a booking — POST /api/bookings/{id}/reassign

Accept exactly:

    {"new_centre_id": 2}

Inside one `BEGIN IMMEDIATE` transaction, re-read the booking and require active status and a true reassignment flag. Its linked request must still have category `cooling_space` and status `open` or `in_progress`. The destination must differ from the current centre, exist, be open and have capacity at the time of saving.

Update the existing booking's centre, clear its flag and advance its update timestamp. Preserve booking ID, request ID, creation timestamp and active status. Record one `booking.reassigned` event with the old/new centre IDs and boolean flag values before committing. Return **200** with the existing booking representation. Reassignment does not cancel/recreate a booking or change the linked request.

| Rejection | HTTP / code |
| --- | --- |
| Matched path ID outside the supported range, invalid body ID, malformed JSON or extra fields | 400 `invalid_request` |
| Missing booking | 404 `booking_not_found` |
| Missing linked request or destination | 404 `request_not_found` / `centre_not_found` |
| Cancelled/unflagged booking or same destination | 409 `invalid_reassignment` |
| Ineligible request category/status | 409 `request_not_cooling_space` / `request_not_bookable` |
| Closed/full destination | 409 `centre_closed` / `centre_full` |

Every failed move, including audit failure, preserves the original booking, timestamps, availability and audit history. A retry after success returns **409** `invalid_reassignment` because the booking is no longer flagged. Retrieve the current booking before choosing another operation.

Closure, creation, cancellation and reassignment all acquire the SQLite write lock before checking and writing. A creation/move that commits before closure may then be flagged by that closure; if closure commits first, creation/movement into that destination is rejected. Competing moves cannot exceed capacity or move an already-unflagged booking twice.

**Scope:** this implements the approved backend baseline. Francis's separate detailed change request has not been supplied; reconcile it when available without claiming its contents have been checked. Automatic reassignment, centre reopening, Django closure/reassignment controls and Andre's AI workflows remain separate.

## 11. Exact possible-duplicate reviews (US11)

Two different requests match only when both have nonblank normalised name, phone and town/city, all three normalised values match, their categories are identical, and each status is `open` or `in_progress`. An open request can match an in-progress request. Area is neither required to match nor sufficient by itself; bookings are not used to infer identity.

Names and towns use NFC Unicode normalisation, casefolding, trimming and collapsed internal whitespace. Accents and punctuation are retained. Phones remove only spaces, parentheses and hyphens; leading zeroes and international prefixes remain significant. `07700 900001` matches `07700-900001` but does not match `+44 7700 900001`. No fuzzy matching, country-code inference or AI is used. Shared contact details can produce false matches; typos, meaningful spelling/punctuation differences and alternative phone prefixes can miss real duplicates. A match is a review prompt, not proof of identity.

All four endpoints use strict positive SQLite 64-bit IDs. Path IDs accept ASCII decimal digits and leading zeroes; malformed, zero or oversized IDs return 400 `invalid_request`. Unknown valid request IDs return 404 `request_not_found`. Responses use `Cache-Control: no-store`.

**GET /api/requests/{id}** requires `requests:read` and returns the existing full request representation, including private details for authorised comparison. It makes no changes. The existing list/PATCH contracts remain in place. Related bookings require separate `bookings:read` access.

**GET /api/requests/{id}/duplicate-candidates** requires `requests:read`. Example **200** response:

```json
{
  "request_id": 12,
  "request_updated_at": "2026-11-22T10:00:00.123Z",
  "candidates": [{"id": 18, "updated_at": "2026-11-22T10:02:00.456Z"}]
}
```

Source, candidates and review status are read within one explicit SQLite snapshot. Candidates are ordered by ID and include only IDs and exact stored versions; an empty result is `"candidates": []`. A pair already accepted or rejected at those same two versions is excluded. It can reappear only after a genuine edit advances at least one version and the pair still matches. No-op PATCH does not requeue it.

**POST /api/requests/{id}/duplicate-reviews** requires `requests:write` and exactly:

```json
{
  "candidate_request_id": 18,
  "decision": "accepted",
  "expected_request_updated_at": "2026-11-22T10:00:00.123Z",
  "expected_candidate_updated_at": "2026-11-22T10:02:00.456Z"
}
```

`decision` is `accepted` or `rejected`; the candidate ID is a JSON integer, not a boolean/string. Versions must be nonblank strings copied unchanged from GET. They are opaque comparison values, not trusted timestamps. Extra fields, invalid types and self-matches return 400 `invalid_request`; clients cannot supply the actor.

Under `BEGIN IMMEDIATE`, the service re-reads both requests and existing reviews. IDs and their corresponding versions are sorted together into the canonical lower/higher pair. Exact current or historical replay of the same decision returns the saved row with **200**, without writes, even if the pair is now ineligible. The opposite decision for the same pair/versions returns **409** `duplicate_review_conflict`. An unreviewed submission with either outdated version returns **409** `stale_review`; current versions that fail matching return **409** `not_duplicate_candidate`.

A first valid decision returns **201** with `id`, `request_id_low`, `request_id_high`, `version_low`, `version_high`, `decision`, `staff_user_id` and UTC `created_at`. The review and one `duplicate.reviewed` audit event commit together; an audit insert failure rolls both back. The audit payload contains only canonical request IDs and the decision. Acceptance changes neither request nor any booking, status or capacity.

**GET /api/requests/{id}/duplicate-reviews** requires `requests:read` and returns `{request_id, request_updated_at, reviews}`. Each saved row has the fields above plus `is_current`, derived by comparing both saved versions with current request versions in the same read snapshot. Rows are ordered by review ID; history is retained for both pair orders.

**Deliberate limitation:** an unchanged mistaken decision cannot be overwritten. A future correction workflow would need append-only superseding decisions; none is implemented here. Do not edit review or audit history to correct it.

**Frontend handoff:** Jude can integrate candidate comparison, decisions and current/history state into his existing request page. On 409, refresh details/candidates/history and require a new staff decision; do not blindly retry stale versions. The request/search interface is integrated, but no duplicate-review controls or standalone duplicate page have been added.

## 12. Current-state JSON/CSV reporting (US15)

**GET /api/reports/summary** requires both `requests:read` **and** `bookings:read`. Missing authentication returns 401; a valid token missing either permission returns 403. Omitted `format` and `format=json` return `application/json`; `format=csv` returns `text/csv` with `Content-Disposition: attachment; filename="heatshield-summary.csv"`. Unknown/repeated query parameters or unsupported formats return 400 `invalid_request`. Both formats use `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`.

JSON always contains every fixed bucket, including zeroes. An empty database returns:

```json
{
  "generated_at": "2026-11-22T10:00:00.123Z",
  "requests": {
    "total": 0,
    "by_status": {"open": 0, "in_progress": 0, "resolved": 0, "cancelled": 0, "unknown": 0},
    "by_category": {"cooling_space": 0, "welfare_visit": 0, "practical_assistance": 0, "unknown": 0}
  },
  "bookings": {"total": 0, "by_status": {"active": 0, "cancelled": 0}, "needs_reassignment": 0}
}
```

One aggregation service reads all counts in a single explicit SQLite snapshot, then returns detached summary values for rendering. Requests are counted directly, so historical bookings cannot multiply them. Unexpected persisted request statuses/categories map to `unknown`, never arbitrary output labels. Reassignment counts only active bookings with a true flag. Request status/category buckets each sum to request total; active plus cancelled bookings equals booking total, and flagged bookings cannot exceed active bookings.

CSV renders the same computed counts with header `metric,category,count` and 14 deterministic data rows: request total, the five request-status buckets, four request-category buckets, booking total, two booking-status buckets, then active reassignment count. Labels are fixed and counts are integers; the JSON-only generation timestamp is omitted. No names, phones, IDs, areas, descriptions or other free text appear in either report. Separate report requests can differ after writes; JSON/CSV count equality applies to the same database state.

No historical analysis, charts, waiting-time metrics or area-level counts are included. Future UI work should first assess a small summary/export control on Jude's existing dashboard, using the combined-permission token and safe download contract. A standalone report page is not required or implemented.

## 13. AI approval integration — Andre

**Planned; not yet implemented. Transaction integration is a required follow-up:** `BookingService` currently starts and completes its own transaction. Before Andre integrates atomic AI approval, transaction ownership must allow the approval, booking and audit changes to succeed or fail together. Calling the present service inside an independently managed approval transaction does not supply that guarantee. Agree and implement that boundary before adding approval. Transaction ownership has not yet been refactored.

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

- `python -m pytest tests -q` runs the backend suite using isolated SQLite data. It covers request creation/update/search/filtering, versions and concurrency; booking rules, permissions and concurrency; duplicate reviews; reporting; and Flask migrations. Token tests use fictional user/group objects and verify Django-issued tokens in Flask, including combined groups and request/booking permission isolation.
- `python frontend/manage.py test frontend -v 1` discovers the separate Django suite, including future test modules under `frontend/`, with real test users, groups, sessions and templates. Request and booking interface integration tests exercise Flask routes through an in-process test client; other transport tests use mocked responses. These are not browser tests or live HTTP tests between deployed servers. Restricting pytest to `tests/` avoids duplicate Django discovery.
- Run `python frontend/manage.py check`, `python -m pip check` and `git diff --check`; inspect untracked files separately. Pytest alone is not the full project test suite.
- ID regressions are grouped in `tests/test_booking_id_validation.py`, including the SQLite boundary, long query IDs, leading zeroes and unchanged data after invalid writes. The existing concurrent booking test uses separate SQLite connections to check that the last place cannot be allocated twice.
- Request/booking rule regressions are grouped in `tests/test_request_booking_consistency.py`. They cover booking eligibility through the API, active-booking update conflicts, unchanged data and timestamps on rejection, cancelled history, compatible/no-op updates and cancellation followed by a request update. Six deterministic concurrency cases exercise both operation orders for terminal-status and category changes using separate SQLite connections.
- Audit and centre-operation tests cover audit validation/privacy, locked before-values, no-ops/rejections, closure, reassignment and rollback on late audit failures. Ten deterministic concurrency cases cover closure versus creation, destination closure versus movement, competing moves and cancellation versus reassignment on separate SQLite connections.
- US11 tests cover exact matching and its limits, private-data exclusion, canonical ID/version pairs, immutable history, replay/conflict/stale handling, audit rollback and request/review races. Version tests cover legacy ISO values, backwards clocks and unchanged versions after no-op, rejected or rolled-back updates. Migration tests use application startup for fresh/version-1 databases, repeated startup, failed migrations and unsupported future versions.
- US15 tests cover both required permissions separately, empty and unknown buckets, JSON/CSV parity and privacy, count invariants and a writer committing between report queries without changing that report's snapshot.
- OpenAPI/documentation checks validate the specification, compare documented operations with Flask routes and verify the opt-in/read-only documentation boundary. Keep the contract and examples aligned with actual response schemas when changing an endpoint; existing behaviour tests remain the authority for business rules.

**Automated workflow (US14):** `.github/workflows/tests.yml` runs on pull requests targeting `main`, pushes to `main` and manual dispatch. Official checkout/setup-python actions use Python 3.12 and fictional test-only settings. Separate steps install `requirements.txt`, run `pip check`, `pytest tests -q`, Django directory discovery and Django system checks, in that order. Command failures fail the job; no private API credentials are required. Local checks do not prove GitHub execution: a successful PR-triggered run has been observed on commit `9c232a5` with Python 3.12; the newly integrated commit requires another successful run, and an intentionally failing test must still be shown to fail the job.

**Retained later verification requirements:**

- Jude owns further interface verification, including browser and deployed Django-to-Flask checks beyond the automated in-process tests. Andre tests future AI approval integration, pending-state behaviour after 409 conflicts, exclusion of personal data from AI input and manual bookings during AI failure/time-outs.
- Use feature branches and peer review under `docs/collaboration.md`. Record only actual commands and observed results, not reconstructed test-first evidence.

## 15. Open points for team review

1. Jude and the team: confirm the remaining request field/form choices, including `area`, category and priority, and decide whether broader lifecycle restrictions such as preventing reopening are needed. The request/booking consistency rules in Section 3.2 are implemented. Request IDs and resident fields are already present in the Flask model.

2. Mateusz, Jude and Andre: use the implemented request and booking authentication contract in Section 8. Local administrators provision the documented groups and accounts. Agree permissions and group mapping for the later AI operations before adding those endpoints.

3. Andre: provide detailed request/response schemas for the Section 13 AI endpoints. Agree transaction ownership so approval, the shared booking service and auditing can commit or roll back together before integration.

4. All: agree ownership of future Flask migrations using the existing versioned mechanism. Version 1 supplies audit storage and version 2 adds immutable duplicate-review history. `CREATE TABLE IF NOT EXISTS` does not alter existing columns, and Django migrations do not migrate Flask tables.

5. All: reconcile the implemented closure/reassignment baseline with Francis's separate detailed change request when it is supplied. It has not yet been reviewed.
