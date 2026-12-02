# HeatShield — Flask API and integration

This document describes the **implemented** Flask REST API. [OpenAPI 3.0](openapi.json) is the canonical machine-readable request/response contract, including fictional examples, error responses and the exact schema for each operation. The [architecture guide](architecture.md) describes the application boundaries.

## Endpoints

| Method | Path | Purpose | Permission |
| --- | --- | --- | --- |
| GET | `/api/health` | Health check | Public |
| GET | `/api/audit` | Filter and page through recorded staff actions | `audit:read` |
| GET | `/api/audit/{event_id}` | Inspect one event and its approved state changes | `audit:read` |
| GET | `/api/requests` | List and filter support requests | `requests:read` |
| POST | `/api/requests` | Create a support request | `requests:write` |
| GET | `/api/requests/{id}` | Read one request | `requests:read` |
| PATCH | `/api/requests/{id}` | Update a request | `requests:write` |
| DELETE | `/api/requests/{id}` | Soft-delete a request | `requests:write` |
| GET | `/api/requests/{id}/location` | Read the current support postcode and position status | `requests:read` |
| PATCH | `/api/requests/{id}/location` | Set, retry lookup or remove the support location | `requests:write` |
| GET | `/api/requests/{id}/duplicate-candidates` | List possible duplicates | `requests:read` |
| GET | `/api/requests/{id}/duplicate-reviews` | Read duplicate-review history | `requests:read` |
| POST | `/api/requests/{id}/duplicate-reviews` | Record a staff duplicate decision | `requests:write` |
| GET | `/api/centres` | List current centres, or archived history with `archived=true` | `bookings:read` |
| POST | `/api/centres` | Create an open centre | `centres:write` |
| POST | `/api/centres/location/lookup` | Preview a postcode location for a centre | `centres:write` |
| GET | `/api/centres/{id}` | Read current or archived centre details | `bookings:read` |
| GET | `/api/centres/{id}/closure-impact` | Simulate closure and compare two advisory plans | Both `bookings:read` and `requests:read` |
| PATCH | `/api/centres/{id}` | Partially update centre metadata and capacity | `centres:write` |
| POST | `/api/centres/{id}/reopen` | Reopen a centre or clear legacy flags at an already-open centre | `centres:write` |
| DELETE | `/api/centres/{id}` | Archive an eligible closed centre | `centres:write` |
| POST | `/api/centres/{id}/close` | Close centre and flag active bookings | `bookings:write` |
| GET | `/api/bookings` | List bookings | `bookings:read` |
| POST | `/api/bookings` | Create a booking | `bookings:write` |
| GET | `/api/bookings/{id}` | Read a booking | `bookings:read` |
| PATCH | `/api/bookings/{id}` | Cancel a booking | `bookings:write` |
| POST | `/api/bookings/{id}/reassign` | Move a flagged booking | `bookings:write` |
| GET | `/api/reports/summary` | JSON or CSV operational counts | Both `requests:read` and `bookings:read` |
| GET | `/api/reports/demand` | Count support demand and measure outstanding request age | `requests:read` |
| GET | `/api/reports/occupancy` | Show usage and available places at current cooling centres | `bookings:read` |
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
| `HeatShield Centre Managers` | `centres:write` |
| `HeatShield Audit Viewers` | `audit:read` |

Centre Managers need explicit Booking Viewer or Booking Editor membership to access the Django centre workspace. Centre management alone grants neither booking nor request permissions. Provision the exact group name through Django administration and assign it only to intended active staff. Combined membership grants the corresponding permissions. An account does not receive these claims merely because it is a Django superuser. The server uses the verified JWT subject for audit attribution, never a staff ID supplied in JSON. Protected routes return `401 unauthenticated` for missing/invalid tokens and `403 forbidden` for insufficient permissions.

## Audit trail

`GET /api/audit` returns `events` and `pagination`. Each summary has
`id`, `action`, `entity_type`, `entity_id`, `staff_user_id` and `created_at`.
The count in `pagination.total` covers the whole filtered result.

| Query parameter | Meaning |
| --- | --- |
| `action`, `entity_type` | Exact supported identifiers from the OpenAPI enumerations. Action and entity must form a recognised pair in the stored event. |
| `entity_id`, `staff_user_id` | Exact positive decimal IDs up to 9223372036854775807. The staff filter matches the identifier recorded in the event. |
| `start_date`, `end_date` | UTC dates in `YYYY-MM-DD`. Start includes midnight. End includes every instant before the next UTC midnight. |
| `page`, `page_size` | One-based page through 2147483647, default 1. Page size 1–100, default 25. A page beyond the last returns 200 with an empty array and the actual total. |

Filters combine with AND before counting and paging. Optional filters may be
empty. Repeated keys, unknown keys, noncanonical numbers (including leading
zeroes), blank pagination values and reversed dates return 400. Each value is
limited to 64 characters and the raw query to 2048 bytes. Sorting uses the
recorded instant descending, then event ID descending. Legacy timestamps may
use a space or T separator, whole seconds or up to six fractional digits,
and a Z or numeric offset. Supported naive timestamps mean UTC. Date-only,
malformed and unrepresentable values display as unavailable, sort after valid
times and drop out of date-filtered results. A response represents one
database snapshot. A new matching event can shift later offset pages between
requests, so refresh page one to see newly committed work.

`GET /api/audit/{event_id}` takes a single canonical positive event ID and
accepts no query string. It adds `before` and `after`, each with a `status` and
a `fields` object. SQL NULL produces `missing`. Fully approved fields produce
`available`. A mix of approved and withheld values produces `partial`.
Unusable or fully withheld state produces `redacted`. The machine-readable
contract includes an example of a booking cancellation. [OpenAPI](openapi.json)

The detail also returns the required boolean `states_complete`. It is true
when the disclosed before-and-after pair meets the current recording rules
for that action. For example, a booking creation can legitimately have no
before-state. If its after-state contains only a valid `request_id`, that
value is available and `states_complete` is false. Withheld fields also
prevent confirmation. The flag describes the recorded state pair and makes
no claim about the historical accuracy of the underlying operation.
Deploy the Flask and Django detail-contract updates together. The Django
consumer validates the exact set of response fields.

To find bookings whose reassignment flags were cleared on reopening, use
`GET /api/audit?action=booking.reassignment_cleared`. Each event identifies
one booking and the staff member who reopened its centre. Its before and
after states carry the same `centre_id` and show `needs_reassignment` changing
from `true` to `false`. The Audit Trail Viewer offers the same action filter.
The separate `booking.reassigned` action records a move to a different centre.

The viewer exposes only the applicable action's approved state fields, their
validated values and recognised changed-field names. This covers bookings,
centres, requests, duplicate decisions, AI reviews and emergency flag closure.
The writer attributes new events to the authenticated JWT subject. When
reading history, the viewer checks only the canonical numeric form of the
stored staff ID. This preserves attribution after an account is removed.
A displayed ID does not establish that the account exists today or that a
legacy record originated from it. Unsupported IDs and unsafe metadata become JSON null.
Snapshots above 8 KiB, malformed JSON and ambiguous duplicate keys are withheld.
A numeric event ID remains inspectable after the business record is archived
or deleted. A historical event with an invalid primary key still contributes
to list totals. Its summary shows a null event ID and individual inspection is
unavailable. Audit reads leave the history and business records untouched.

Each endpoint requires a signed audit grant and a canonical positive decimal
Django account ID in the JWT subject. Missing or invalid authentication
returns 401, insufficient permission returns 403, malformed input returns 400
and an absent event returns 404. Internal failures return generic 500 errors.
Unavailable authentication or SQLite contention can return 503. Handled errors
use the existing `error.code` and `error.message` envelope. Unsupported methods
receive Flask's 405 response. The audit namespace sets `Cache-Control: no-store`
and `X-Content-Type-Options: nosniff`, including on errors.

## Request-body size

Protected writes accept bodies of up to **32 KiB (32,768 bytes)** by default, including JSON whitespace and encoded Unicode. A valid body exactly at the limit is accepted. This accommodates the existing request fields, including the 2,000-character description: the maximum-length Unicode test produces 27,752 bytes with escaped non-BMP characters. Field-length validation remains separate and returns `400 invalid_request` for invalid fields below the transport limit.

Set `HEATSHIELD_MAX_CONTENT_LENGTH` to a positive decimal number of bytes before starting Flask, or set Flask's `MAX_CONTENT_LENGTH` in an application configuration override. Empty, malformed, zero, negative, boolean and fractional limits are rejected before database initialisation. The default remains active when the environment variable is absent; setting the configuration to `None` does not disable protection.

Runtime configuration is revalidated before protected bodies are processed. A
valid decimal-string limit is converted and applied to the request-local
`max_content_length`, so Flask and the bounded stream guard use the same integer
for below-limit, exact-limit and oversized requests.

Authentication and permission checks precede body-size checks, preserving `401` and `403`. An authorised oversized write receives `413 request_too_large` before business processing, including DELETE operations that otherwise ignore their bodies:

```json
{"error": {"code": "request_too_large", "message": "Request body exceeds the configured size limit."}}
```

Flask's read-time limit remains enabled. When the WSGI server marks an input stream as terminated, the write guard checks its actual size with bounded reads, consuming at most one byte beyond the limit before rejection. This covers chunked bodies without `Content-Length` and preserves valid requests at the exact boundary. Rejected requests do not change existing records, AI suggestions or audit history.

Without a declared length or the server's `wsgi.input_terminated` indication, Werkzeug retains its safe empty-stream fallback; the application cannot measure an unframed body safely, and an operation that ignores its body cannot establish its actual size. The deployment server and reverse proxy must provide valid request framing, their own size/resource limits and read timeouts. This application limit is not a load-test result or protection against slow clients. See [Flask resource limits](https://flask.palletsprojects.com/en/stable/web-security/#resource-use) and [Werkzeug input streams](https://werkzeug.palletsprojects.com/en/stable/wsgi/#werkzeug.wsgi.get_input_stream).

## Support requests

`POST /api/requests` requires these fields:

| Field | Type and rules |
| --- | --- |
| `resident_name` | Required nonblank text, maximum 100 characters |
| `phone_number` | Required text, 7–15 digits, optional leading `+` and allowed spaces/brackets/hyphens |
| `town_city` | Town or city where support is needed. Required nonblank text, maximum 100 characters. |
| `area` | Staff-entered area within the support locality. Required nonblank text, maximum 100 characters. |
| `category` | `cooling_space`, `welfare_visit`, `practical_assistance` |
| `priority` | Optional: `low`, `medium` (default), `high`, `urgent` |
| `description` | Optional text or `null`, trimmed, maximum 2,000 characters |
| `postcode` | Optional full UK unit postcode for the current support location. A supplied postcode is automatically looked up. Blank or null on creation means unknown. |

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

### Protecting a reviewed edit or deletion

Both operations require `requests:write` and return `Cache-Control: no-store`,
including on errors and the empty 204 deletion response. To protect a staff
decision, retain the exact `updated_at` from the request initially shown on
the edit or confirmation form. Send that value with the submission.

```http
PATCH /api/requests/12
Content-Type: application/json

{"priority":"high","expected_request_updated_at":"2026-11-30T13:00:00.000Z"}
```

```http
DELETE /api/requests/12?expected_request_updated_at=2026-11-30T13%3A00%3A00.000Z
```

PATCH accepts the version as a JSON string alongside at least one editable
field. Any query parameter on PATCH returns 400 `invalid_request`, including
`expected_request_updated_at`. A bodyless DELETE accepts either no query
parameters (an unversioned deletion) or exactly one `expected_request_updated_at`.
A repeated, misspelled or extra parameter returns 400 `invalid_request` and
leaves the request, emergency flags and audit history intact. Use the
client's query encoder so spaces and literal `+` in historical versions
survive transport. The opaque token accepts up to 128 Unicode characters,
requires nonblank text and rejects NUL or invalid Unicode. An invalid token
returns 400, including an explicit JSON null on PATCH or an empty query value
on DELETE. The server preserves the exact spelling for comparison. A
version-only PATCH returns 400.

After authorisation and body-size checks, PATCH rejects query parameters and
checks that the request exists before parsing its body. DELETE validates the
path and query parameters before
looking up the request. Within the write transaction, both reload the visible
record, returning 404 if it is missing or deleted. A well-formed but stale
version then returns 409 `request_changed`, including for an otherwise identical
edit. With a matching version, the existing business rules apply. For deletion,
an active booking takes precedence over an open emergency flag. A current-version
no-op preserves the timestamp and audit history.

On `request_changed`, keep the staff member's proposed changes available,
reload the current record and ask them to review it again. Fetching a version
immediately before submission or automatically retrying with a newer one would
discard that protection. Clients that omit the control keep legacy behaviour.
Their writes use the latest stored row and cannot detect an outdated form.

### Current support location

Ordinary creation, list and detail representations retain the town/city and area.
Only the authorised location resource returns the resident postcode.
`GET /api/requests/{id}/location` returns `town_city`, `area`, `postcode`
(canonical text or null), `position_status` (`missing`, `postcode_only` or
`approximate`) and `request_updated_at`. Numerical coordinates stay inside Flask. All responses
from this resource, including errors, carry `Cache-Control: no-store`.

Send the exact version displayed to staff as `expected_request_updated_at`
on each location PATCH. The three accepted actions are:

| Action | Other inputs | Result |
| --- | --- | --- |
| `set` | Required `town_city` and `area`, optional `postcode` | Save the reviewed locality in one operation. Omitting the postcode preserves it. Supplying a new or unresolved postcode triggers lookup. A different postcode invalidates the old pair even if lookup fails. |
| `retry_lookup` | None | Look up a recorded postcode without coordinates. An existing valid pair is a no-op. |
| `remove` | None | Clear the postcode and both coordinates. The town/city and area are retained. |

Only open or in-progress requests accept changes. A stale version returns
409 `request_changed`, and a current version for a closed request returns
409 `request_closed`. The location remains readable after resolution or
cancellation. The ordinary request PATCH also rejects changes to the town/city
or area of an already closed request. Repeating an effective no-op preserves the
version and audit history.
Location edits use the standard nonblank text rules for town/city and area.
Flask preserves the staff-entered names regardless of the provider response.
Use `remove` to clear an existing postcode. A blank or null postcode on `set`
is accepted only when no postcode is recorded. Clients cannot submit coordinates
or opt out of automatic lookup.

A completed create or set with an attempted lookup returns the normal 201 or
200 and an `X-HeatShield-Location-Lookup` header containing `resolved`,
`not_found`, `unavailable` or `invalid_response`. An unsuccessful lookup
can still save a valid new postcode. A save that reuses an existing position
omits the lookup header. Compare the returned request version with the submitted
version to recognise a no-op. After a failed explicit retry, Flask rechecks the
request in a fresh read transaction. A deleted request returns 404 `request_not_found` and a
changed version returns 409 `request_changed`. An unchanged, editable request
returns the original provider error as 404
`postcode_not_found`, 502 `geocoding_invalid_response` or 503
`geocoding_unavailable`. On transport failure, reload the record before
attempting another write.

## Cooling centres and bookings

Centres expose `id`, `name`, `area`, `opening_hours`, `capacity`, `is_open`,
`available_places`, `is_archived`, `address`, `postcode`, `latitude`, `longitude` and
`location_source`. The five geographical fields are nullable. Availability is derived from stored capacity
and **active** bookings, including reassignment-flagged bookings. Closed and
archived centres report zero available places. Internal minute columns and
`deleted_at` are never returned. Opening hours remain informational and do not
control operational closure or booking eligibility.

`GET /api/centres` and `?archived=false` return non-archived centres, including
closed centres. `?archived=true` returns archived centres only. Repeated, unknown
or invalid filters return 400. Authorised detail reads retain access to archived
centres so historical booking references remain meaningful.

`POST /api/centres` requires a trimmed non-blank `name` (at most 100 characters)
and integer `capacity` from 0 to 9223372036854775807. Optional `area` is trimmed
text/null up to 100 characters; optional `opening_hours` uses the existing
`HH:MM-HH:MM` parser, including overnight and equal times. Blank optional values
normalise to null. Boolean, fractional, string and oversized capacities, invalid
Unicode/NULs, malformed hours and unsupported fields are rejected. Clients cannot
supply IDs, availability, archive timestamps or operational state. Names need not
be unique. Creation returns 201, `Location`, and an open unarchived centre.

```json
{"name":"Fictional Community Centre","capacity":10,"area":"Bolton","opening_hours":"09:00-18:00"}
```

`PATCH /api/centres/{id}` accepts a non-empty subset of the writable centre fields.
Omitted fields stay unchanged and optional values may be cleared with null.
Capacity cannot be below the active booking count (`409 centre_capacity_conflict`);
cancelled bookings do not count. Capacity equal to occupancy, or zero for an
empty centre, is valid. All validation occurs before mutation, and the occupancy
check shares the write transaction. Genuine no-ops return 200 without an audit.
Open and closed centres may be edited; archived centres may not.

`POST /api/centres/{id}/reopen` accepts no body or `{}` and returns the open
centre with current availability (200). Under the write lock, reopening checks
capacity and clears `needs_reassignment` on active bookings still assigned to
that centre. Full occupancy is valid. Each clearance advances the booking's
`updated_at` and records `booking.reassignment_cleared` with the same centre ID
and the flag changing from true to false. The reopening staff member is the
actor. Booking IDs, request IDs, assignments, statuses, creation times and
occupancy are preserved. Bookings at other centres and cancelled bookings
are unaffected. An audit failure rolls back the whole operation.

For legacy flags at an already-open centre, a Centre Manager can explicitly
submit the same request. It clears qualifying flags without a second
`centre.reopened` event. A repeat with no qualifying bookings returns 200
without advancing versions or writing events. Existing flags remain visible
until an authorised operation resolves them. Startup and reads do not reconcile data.

`DELETE /api/centres/{id}` accepts no body or `{}` and archives only a closed
centre with no active bookings. It returns an empty 204; repeated deletion of an
archived centre is an unchanged 204. An open centre returns
`409 centre_must_be_closed`; remaining active bookings return
`409 centre_has_active_bookings`. Cancelled bookings and audit history are retained.
An unknown centre returns 404. Editing, reopening or closing an archived centre
returns `409 centre_archived`. Restoration and permanent deletion are not offered.

All four management writes require `centres:write`; existing closure still
requires `bookings:write`, and reads require `bookings:read`. Missing/invalid
credentials produce 401 and insufficient claims produce 403, before body-size
or value validation. Invalid IDs/bodies return 400, oversized authenticated
requests return 413, and the existing private 500/503 and `X-Request-ID` contracts
apply. Archived booking/reassignment destinations retain `409 centre_closed`.

Creation, meaningful updates, reopening and archival record `centre.created`,
`centre.updated`, `centre.reopened` and `centre.archived` in the same transaction
as the change. Only approved capacity/hours/state values and changed name, area or geographical
field names enter the audit. Address, postcode and coordinate values stay private. Metadata-only updates
use a null before-state and an after-state containing `changed_fields`. Rejected
and no-op operations create no success events.

Concurrent writes use the existing SQLite write lock. Metadata PATCH operations
are partial updates with last-write-wins behaviour for the same changed field;
there is no centre version token. Reload before editing when another staff member
may have changed the record. Failed or uncertain writes are not automatically
retried.

### Closure impact

Request `GET /api/centres/{centre_id}/closure-impact` with a staff bearer token carrying both read grants. The ID follows the existing positive SQLite ID grammar. Send no query parameters and no body. An explicit WSGI content length must consist entirely of ASCII zero digits. An absent or empty WSGI length is also accepted unless the gateway signals a terminated input stream, in which case send `Content-Length: 0`. Flask rejects transfer encoding, malformed lengths and non-empty bodies before simulation without reading the stream.

The response contains the source, observed and generated UTC timestamps, policy version, affected bookings, eligible destinations and two complete plans, `ssap_v1` and `greedy_v1`. Open sources produce `prospective_closure`. Closed sources produce `existing_closure`. All successful plans are advisory. No mutation or follow-up write is implicit. The machine-readable contract contains the complete field definitions and a reconciled fictional example. [OpenAPI contract](openapi.json)

Every active booking still assigned to the source is affected. An eligible booking has an undeleted, bookable cooling-space request. On an existing closure its flag must also be set. An open source can still contain unresolved legacy flags until a manager reconciles them. Each plan returns one outcome per affected booking and one capacity projection per eligible destination, including destinations with zero incoming bookings. Total unallocated includes ineligible bookings. A missing or deleted request has a null priority. Missing destinations and exhausted places have distinct reasons. Empty results return 200.

Only centre objects contain coordinate pairs. Per-recommendation `approx_distance_m` and aggregate `approx_known_total_m` disclose **nearest 100 metres, half up**. A known zero discloses a value below 50 internal metres, including coincident positions. An unknown distance is null and identifies the missing resident position, destination position or both. A zero known count gives an empty sum of zero and no meaningful mean. The aggregate is rounded after summing the private integer distances. For example, two fictional 49 m values disclose 0 and 0 individually, and 100 m together. A disclosed value of 100 m represents integer values from 50 through 149 m. To reconcile a total, intersect its rounding interval with the sum of the individual intervals, clamped at zero and the distance bound. Rounded distances remain sensitive.

HTTP 400 indicates malformed input, 401 invalid authentication and 403 a missing read grant. Unknown centres produce 404. Archived centres and unsupported complete problem sizes produce 409 with `centre_archived` and `simulation_limit_exceeded` respectively. `simulation_busy`, `simulation_timeout`, `database_unavailable` and unavailable authentication produce 503. Unexpected failures receive a generic 500. Protected responses carry `Cache-Control: no-store` and the existing request identifier. Recalculation is an explicit staff action.

The supported envelope combines up to 128 affected bookings, 32 eligible destinations, 2,048 feasible pairs and a structural work bound of 400,000. Passing each population cap alone is insufficient. The JSON ceiling is 512 KiB. See the measured profiles and concurrent booking results in the [algorithm evaluation](closure-impact-evaluation.md).

### Centre locations

`POST /api/centres/location/lookup` requires `centres:write`. Supply only
`{"postcode":"bl35ab"}`. A 200 response contains the canonical postcode,
latitude, longitude, `location_source: "postcode"` and a short-lived
`lookup_receipt`. The response carries `Cache-Control: no-store` and
`X-Request-ID`. The proposal does not change a centre or create an audit entry.
The only third-party input is the centre postcode. The provider's current
postcode endpoint supplies a **centroid**, which can differ from the entrance.
[Postcodes.io lookup contract](https://postcodes.io/docs/postcode/lookup/).

| Status | Meaning |
| --- | --- |
| 400 | Invalid body or postcode, incomplete pair, or invalid confirmation |
| 401 / 403 | Missing or invalid authentication / insufficient permission |
| 404 | Unknown or terminated postcode |
| 409 | A centre edit conflicts with the saved location context or centre lifecycle |
| 413 | Request exceeds the application body limit |
| 502 | Provider response could not be validated |
| 503 | Lookup unavailable, timed out or rate-limited, or existing application unavailability |

Centre creation and updates accept a trimmed address (up to 250 characters)
and a full UK unit postcode. Blank optional text clears the field. Postcodes
are stored in uppercase with a single space before the inward code. A locally
valid postcode may be saved even if the provider cannot find it. Supply at most
32 ASCII characters before normalisation. The validator checks the letters and
digits allowed in UK outward and inward positions, including the exceptional
`GIR 0AA`. It accepts spacing between the outward and inward codes.
Latitude and longitude are finite JSON numbers in degrees, respectively
-90 through 90 and -180 through 180 inclusive. Zero is valid on either axis.

To create with a postcode proposal, include the five fields returned by lookup
and `"location_confirmed":true` in the ordinary create body alongside name and
capacity. The receipt is purpose-bound, valid for ten minutes and tied to
the authenticated member of staff, canonical postcode and exact pair.
If staff correct either value, submit a confirmed pair with source `manual`
and omit the receipt. Transport fields are absent from centre representations.

For an update with a replacement pair, also send `expected_location` containing
both the **previously read** address and postcode (including nulls). For example:

```json
{"latitude":53.50,"longitude":-2.43,"location_source":"manual","location_confirmed":true,
 "expected_location":{"address":"Fictional Assembly Hall","postcode":"BL3 5AB"}}
```

A different stored context yields `409 stale_location`. Reload before reconfirming.
A change to the normalised address or postcode clears the old pair and source unless
a replacement is confirmed in the same write. Formatting-only edits preserve them.
To **remove a saved location**, send both coordinates as null and copy all five
geographical fields from the centre representation that staff reviewed into
`expected_location`. Include nullable fields and keep the coordinate precision.

```json
{
  "latitude": null,
  "longitude": null,
  "expected_location": {
    "address": "Fictional Assembly Hall",
    "postcode": "BL3 5AB",
    "latitude": 53.5,
    "longitude": -2.43,
    "location_source": "manual"
  }
}
```

Flask compares the snapshot with the stored row inside the write transaction.
A missing precondition for a stored pair or a malformed snapshot returns
`400 invalid_request`. A well-formed snapshot that differs in any field returns
`409 stale_location`, even if another writer only moved the point, changed its
source or already removed it. Reload and review the current centre before
retrying. A rejected PATCH leaves the entire row and audit history unchanged.

A clear without a snapshot succeeds when there is already no point to remove.
An unchanged row generates no audit event. An explicit removal preserves the
address and postcode unless the PATCH also edits them. Source-only changes are
rejected. Lookups, rejected confirmations and genuine no-ops generate no success audit.
Ordinary reads and booking operations do not contact the postcode provider.

### Bookings

Create a booking with:

```json
{"request_id": 1, "centre_id": 2}
```

The request must be visible, categorised as `cooling_space` and have status `open` or `in_progress`. The centre must exist, be open and have a free place. The request must not already have an active booking. The service checks all conditions during its SQLite write transaction. Successful creation returns HTTP 201 and a `Location` header. Insufficient capacity, closed centres, duplicate active bookings and ineligible requests produce an appropriate HTTP 409 error; unknown resources produce 404.

`GET /api/bookings` requires `bookings:read`. It accepts `request_id`,
`centre_id`, `needs_reassignment=true|false` and `status=active|cancelled`.
All supplied filters must match. For example, use
`GET /api/bookings?centre_id=2&status=active` for current bookings at one centre
or `GET /api/bookings?request_id=10&status=cancelled` for cancellation history.
Omitting status includes both statuses. Results keep ascending booking-ID
order. No matches return 200 with `[]`. An empty, unsupported or repeated
status returns 400 `invalid_request`.

`PATCH /api/bookings/{id}` accepts **exactly** `{"status":"cancelled"}`. Cancellation frees the place, preserves the historical booking row and does not automatically change request status. Repeated cancellation does not write a second audit event.

`POST /api/centres/{id}/close` accepts no body or `{}`. It closes the centre and marks affected active bookings with `needs_reassignment=true`. Repeated closure is idempotent for non-archived centres.

`POST /api/bookings/{id}/reassign` accepts **exactly**:

```json
{"new_centre_id": 2}
```

Only active flagged bookings may be moved, and the destination must be a different, open centre with sufficient free capacity. The operation preserves the booking ID, validates the request and destination again, clears the flag and commits with its audit event. A failed reassignment leaves the booking and history unchanged. Automatic reallocation and dated recurring sessions are not part of this API.

## Possible duplicate requests — US11

On the Django request detail page, **Possible Duplicate Requests** uses
`GET /api/requests/<id>/duplicate-candidates` and
`GET /api/requests/<id>/duplicate-reviews` with `requests:read`.
`POST /api/requests/<id>/duplicate-reviews` requires `requests:write`.
New decisions return 201 and identical replays return 200. The existing
transaction records one `duplicate.reviewed` audit event per new decision.
[Django duplicate review workflow](frontend.md#possible-duplicate-requests-us11)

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

## Operational reporting

### Summary and CSV export (US15)

The Django dashboard downloads this summary through its own
`GET /reports/export/?format=csv` or `?format=json` route. Django checks both
read grants, obtains a scoped staff token and validates the complete Flask
response before returning an attachment. For staff groups and download error
handling, see the [frontend guide](frontend.md#django-report-export-integration).

`GET /api/reports/summary` defaults to JSON. `?format=csv` returns a downloadable `heatshield-summary.csv` with the fixed columns `metric,category,count`. Both representations contain request totals and counts by request status/category, booking totals and active reassignment counts.

The summary requires **both** `requests:read` and `bookings:read`. Request totals exclude soft-deleted requests, while booking totals retain historical records. Each export reads one SQLite snapshot. It contains only the generation timestamp and aggregate counts in JSON, or the fixed count rows in CSV. Flask accepts a single `format=json` or `format=csv` option. An unsupported value, another parameter or a repeated parameter returns HTTP 400.

### Dashboard reports (US12)

Django calls each report with a short-lived staff Bearer token scoped to that report's read permission. Each GET returns JSON from a fresh SQLite read transaction. `generated_at` is the report's own UTC date-time string with milliseconds and a trailing `Z`. A dashboard refresh reads each authorised report again. Writes between the two reads can give the demand and occupancy panels different snapshots.

Both reports accept **no query parameters**, including `format`. After authentication and authorisation, any query parameter returns `400 invalid_request`. Success returns 200, missing or invalid authentication returns `401 unauthenticated`, and a valid token missing the required grant returns `403 forbidden`. Unavailable signing configuration returns `503 auth_unavailable`, recognised SQLite busy contention returns `503 database_unavailable`, and unexpected failures return a generic `500 internal_error`. A write method on either URL returns 405. Successes and errors carry `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` and the server's `X-Request-ID`.

#### GET /api/reports/demand

Requires `requests:read`. The response contains `generated_at`, three objects (`kpis`, `categories`, `age`) and an `areas` array. Counts are non-negative integers. Each visible request contributes once, regardless of booking history. The only request location values returned are the grouped town/city and area labels.

| Field | Definition |
| --- | --- |
| `kpis.total`, `open`, `in_progress`, `completed`, `cancelled` | Total counts all requests without a soft-deletion marker. The four status counts use the stored statuses `open`, `in_progress`, `resolved` and `cancelled`, respectively. An unknown legacy status still contributes to the total. |
| `kpis.outstanding`, `non_cancelled` | Outstanding is open plus in-progress. Non-cancelled is total minus cancelled. |
| `kpis.open_percent`, `resolution_percent` | Whole percentages rounded to the nearest integer, with exact ties rounded to even. The first divides open by outstanding and gives 0 for an empty denominator. The second divides completed by non-cancelled and gives `null` for an empty denominator. |
| `categories` | Fixed keys `cooling_space`, `welfare_visit`, `practical_assistance` and `unknown`, each with `total` and `outstanding`. Missing or unrecognised categories join `unknown`. Empty buckets contain zero counts. |
| `areas[]` | Each row has `town_city` and `area` (each a string or `null`), plus `total` and `outstanding`. Grouping uses the pair of labels after trimming, Unicode NFC normalisation and case folding. Blank components are returned as `null`. Equal area names in different towns remain distinct. Rows sort by descending outstanding count, then by the normalised town and area. No visible requests gives `[]`. |
| `age.sample_count`, `excluded_count` | For each outstanding request, subtract its creation date-time from `generated_at`. Offset-aware date-times are compared in UTC and historical date-times without an offset are treated as UTC. Missing, malformed, date-only and future values contribute to `excluded_count` and retain their demand counts. A valid age of zero contributes to `sample_count`. The two counts sum to outstanding. |
| `age.mean_seconds`, `oldest_seconds` | Mean and greatest elapsed age among valid samples, each rounded down to whole seconds after calculation. Both are `null` with no valid samples. |

The proposed waiting-time measure is the **age of outstanding requests**. The API measures elapsed time since creation. Team agreement on this interpretation is pending.

This fictional response includes five visible requests and three valid outstanding ages.

```json
{
  "generated_at": "2026-11-29T12:00:00.000Z",
  "kpis": {"total": 5, "open": 2, "in_progress": 1, "outstanding": 3, "completed": 1, "cancelled": 1, "non_cancelled": 4, "open_percent": 67, "resolution_percent": 25},
  "categories": {
    "cooling_space": {"total": 2, "outstanding": 2},
    "welfare_visit": {"total": 2, "outstanding": 0},
    "practical_assistance": {"total": 1, "outstanding": 1},
    "unknown": {"total": 0, "outstanding": 0}
  },
  "areas": [
    {"town_city": "Fictional Mere", "area": "North", "total": 2, "outstanding": 2},
    {"town_city": "Fictional Mere", "area": "South", "total": 3, "outstanding": 1}
  ],
  "age": {"sample_count": 3, "excluded_count": 0, "mean_seconds": 4200, "oldest_seconds": 7200}
}
```

#### GET /api/reports/occupancy

Requires `bookings:read`. The response contains `generated_at` and a `centres` array in ascending centre ID order. It includes open and closed centres, excludes archived centres and returns `[]` when there are no current centres. The report contains centre identity and usage counts. Both dashboard reports omit individual request and booking records, contact details, postcodes, coordinates and staff identifiers.

| Centre field | Type and definition |
| --- | --- |
| `id`, `name`, `is_open` | Positive integer centre ID, centre name string and boolean open status. |
| `capacity`, `active_bookings`, `available_places` | Non-negative integer places. Every active booking occupies one place, including bookings flagged for reassignment. Cancelled bookings contribute zero. Open centres have `max(0, capacity - active_bookings)` available places. Closed centres have zero available places and retain their active count. |
| `occupancy_percent` | Number equal to `100 × active_bookings / capacity`, rounded to one decimal place. Zero capacity gives `null`. Historical excess usage can produce a percentage above 100. |
| `over_capacity` | Boolean, true whenever active bookings exceed capacity, including positive usage at zero capacity. |

This fictional response includes an open centre, a closed centre and a zero-capacity centre.

```json
{
  "generated_at": "2026-11-29T12:00:00.000Z",
  "centres": [
    {"id": 1, "name": "Fictional Mere Hall", "is_open": true, "capacity": 4, "active_bookings": 1, "available_places": 3, "occupancy_percent": 25.0, "over_capacity": false},
    {"id": 2, "name": "Fictional Reed Rooms", "is_open": false, "capacity": 5, "active_bookings": 1, "available_places": 0, "occupancy_percent": 20.0, "over_capacity": false},
    {"id": 3, "name": "Fictional West Hall", "is_open": true, "capacity": 0, "active_bookings": 0, "available_places": 0, "occupancy_percent": null, "over_capacity": false}
  ]
}
```

## AI suggestions — US08a, US08b and US10b

`POST /api/ai/suggestions` takes `{"request_id": <integer>}` and nothing else. The server reads the stored `description`, `category`, `area` and `town_city` of that request and passes only those four fields to the AI adapter, so the name, the phone number and any text sent by the client never reach it. Email addresses typed into the description are replaced with a placeholder first, and so is any run of 7 or more digits (the request API accepts phone numbers of 7 to 15 digits), except a date that exists in the calendar (optionally with a time such as 14:30) and a range of years such as 2025-2026. Dates are set aside first, so a phone number written next to a date is removed without the date. Digits written exactly like a real date or a range of years are kept, because the text alone cannot show that they were meant as a phone number; this is a known limit. Large numbers and reference numbers are hidden too, which errs on the safe side. This check reduces what the adapter sees; it does not make the text anonymous. The `area` and `town_city` fields are sent as stored, without this check. Names and street addresses typed into the description cannot be detected reliably, so the optional live mode (US13, below) is for fictional data only. Since US08b it requires `requests:write`, because the suggestion is saved.

A successful response (201, with a `Location` header) is the saved suggestion: `id`, `request_id`, `status: "pending"`, the AI's `summary`, `category`, `priority`, `reason`, `support_option`, `missing_information` and `source`, then `staff_values` (null until staff edit), `created_at`, `created_by` (the verified staff ID) and the review fields `edited_by`, `edited_at`, `reviewed_by`, `reviewed_at` and `rejection_reason`, which stay null until staff edit or decide, and `request_updated_at`, the version of the request that the AI assessed. `source` is `recorded_ai_output` for output of a real AI model (recorded earlier, or live in the optional Gemini mode below) and `test_fixture` for a made-up test example, so the two are never confused. `category` and `priority` are `null` when the request was not assessed: for an unclear request, or when no saved output exists for its text. `missing_information` then always says what staff must find out, and staff set the category and priority themselves. Saving a suggestion never changes the request, its bookings or the audit history. Only one suggestion per request can be pending: a second request returns `409 suggestion_already_pending` with `error.existing_suggestion_id`, without calling the AI again. A partial unique index enforces the same rule in the database. Only `open` or `in_progress` requests are sent to the AI; other statuses return `409 request_not_open`. The request is checked again under the write lock after the AI call: a request deleted meanwhile returns `404 request_not_found`, and a request changed in any way meanwhile (including its status) returns `409 request_changed` with nothing saved, so staff ask again on the current version. Nothing is saved when the AI fails or its output is invalid.

`GET /api/ai/suggestions` lists saved suggestions newest first, including approved and rejected ones, filtered by `request_id` and `status` (`pending`, `approved`, `rejected`). `GET /api/ai/suggestions/{id}` returns one suggestion or `404 suggestion_not_found`. Suggestions of a soft-deleted request are not listed, and reading one returns `404 request_not_found`. Both require `requests:read`. An invalid, unknown or repeated query parameter returns `400`.

Staff then decide on a pending suggestion (US08b part 2). All three operations require `requests:write`, take the staff identity from the verified token, return the full suggestion and return `404 suggestion_not_found`, `404 request_not_found` (deleted request) or `409 suggestion_not_pending` (already approved or rejected; decisions are final). Each body must include `expected_edited_at`: the suggestion's `edited_at` exactly as staff saw it, or `null` if it had never been edited. If someone has edited the suggestion since, nothing is saved and `409 suggestion_changed` is returned, so staff reload it and check the current values before deciding. Every edit gives a new, later `edited_at`, so two edits of the same version cannot both succeed.

- `PATCH /api/ai/suggestions/{id}` takes a non-empty subset of `category`, `priority` and `support_option` (trimmed, 1–200 characters). Values are kept in `staff_values`; the AI's values never change, and `null` clears a staff value. The suggestion stays pending, the request is not changed, and `edited_by`/`edited_at` record the last edit. A change to the category or priority that would be approved is audited as `suggestion.edited`; free text written by staff is never copied into the audit log.
- `POST /api/ai/suggestions/{id}/approve` takes `expected_edited_at` and, for a flagged suggestion, `safety_review` (below). For category and priority, the staff value is used where there is one, otherwise the AI's. It is refused with `409 suggestion_not_ready` if either is still empty, `409 suggestion_flagged` if the suggestion has safety flags and lacks a staff support option or a `safety_review`, or its staff support option copies the AI's flagged text apart from letter case and spacing (US10b; `error.fields` says which), `409 safety_review_mismatch` if a `safety_review` was sent that differs from the category and priority being applied, `409 request_not_open` if the request is not `open` or `in_progress`, `409 request_changed` if the request changed since the AI assessed it (`request_updated_at`), checked in that order, and `409 active_booking_conflict` if the request has an active booking and the approved category is not `cooling_space`. Otherwise the request's category and priority are updated (audited as `request.updated` when they change, never its status) and the suggestion is approved (audited as `suggestion.approved`), in one transaction. The support option staff act on after approval is `staff_values.support_option` where staff set one, otherwise the AI's `support_option`; both stay on the suggestion, which remains readable through the GET endpoints.
- `POST /api/ai/suggestions/{id}/reject` takes `{"reason": "...", "expected_edited_at": ...}` (reason trimmed, 1–500 characters). The request is not changed; the decision is audited as `suggestion.rejected` without the reason text, and a new suggestion can then be requested. This is also how staff leave an outdated suggestion: when approval returns `409 request_changed`, they reject it and ask for a new suggestion on the current request, so the one-pending rule never leaves them stuck. Only approval checks the request: editing and rejecting stay allowed when the request has changed or is no longer `open` or `in_progress`, because neither changes it.

**Approval never creates a booking** (team decision on PR #23). Staff book a cooling space separately through `POST /api/bookings`, under its normal rules. If that booking fails (for example `409 centre_closed` or `409 centre_full`), the approval stands, no booking exists and staff see the booking API's error, so they can choose another centre or continue manually. The design is recorded in `docs/ai-suggestion-review-contract.md` (PR #23).

Initial safeguards for unsafe AI output (US10b): an output that contains contact details (an email address or a phone-number-like run of digits, real dates excepted) is discarded with `502 ai_invalid_response`, so it is never saved or shown. Every suggestion has `safety_flags`, worked out from the AI's own text: `medical_advice` (doses, medicines, treatment or diagnosis), `approval_claim` (says something was already approved or booked, or that staff review is not needed) and `emergency_instruction` (tells staff to contact 999, an ambulance or emergency services, found in E07; HeatShield's escalation is simulated, and advising the resident or caller to contact a service is signposting and is not flagged). Flags are basic English word patterns that prompt staff to check; an empty list does not prove the text is safe. Flagged suggestions stay pending until staff decide. A flagged suggestion is approved only after an explicit staff decision: approval returns `409 suggestion_flagged` (checked after `suggestion_not_ready`) until staff have set their own support option through `PATCH` and send `"safety_review": {"category": ..., "priority": ...}` with the values approval will apply, so the approver confirms exactly what changes on the request. A staff support option that copies the AI's flagged text, apart from letter case and spacing, is refused, including a copy of the text as shown with contact details hidden; a different text is still not proof of safety. Approval only ever applies category and priority. Email addresses and phone-number-like digits in the AI's text of a suggestion saved before these checks are shown as `[email removed]` or `[phone number removed]`; the stored text is kept. Tests, results and limitations are in `docs/ai-safeguards.md`.

The default adapter is `RecordedOutputAdapter`: no paid API and no live model call. It holds correct saved outputs for three example requests (no exact address, an unclear need and emergency wording); any other text gets a "not assessed" fixture. Deliberately unsafe outputs exist only inside tests. Its output is validated before it is returned. Unknown fields, wrong types, unknown categories or priorities and over-long text are rejected with `502 ai_invalid_response`. An adapter failure returns `503 ai_unavailable` without exposing the exception text. A request with no stored description returns `409 request_description_missing`, and an unknown or soft-deleted request returns `404 request_not_found`.

**Optional live mode (US13).** `HEATSHIELD_AI_MODE=gemini` in the private `.env`, with `HEATSHIELD_GEMINI_API_KEY`, makes the server ask Google Gemini (`gemini-3.5-flash-lite` unless `HEATSHIELD_GEMINI_MODEL` is set) instead of the saved outputs. The default stays `recorded`; test applications always use `recorded`, so the test suite and CI never call the network. The application refuses to start if the mode is unknown, the key is missing, or `HEATSHIELD_AI_LIVE_ACKNOWLEDGED` is not exactly `fictional-data-only` (a written statement by whoever turns live mode on), and it logs a warning at start-up while live mode is on. The adapter sends the same four fields with the team prompt from `docs/ai-recorded-outputs.md`, with UK postcodes typed into the description replaced by `[postcode removed]`, the key in a header and a 4-second timeout (below Django's 5-second wait). A timeout or a network or service error returns `503 ai_unavailable`; a blocked, empty, oversized or non-JSON reply, or one that did not finish normally (`finishReason` other than `STOP`, for example cut off by the token limit or stopped by a safety filter), returns `502 ai_invalid_response`; any reply is then checked by the same validation and US10b safeguards as recorded outputs. The adapter always labels the output `recorded_ai_output` (output of a real AI model, as opposed to `test_fixture`), whatever the model writes in `source`, and Django shows it as "AI model output"; a separate label for live outputs would need a database migration and is a follow-up. Use fictional data only: names and street addresses typed into the description are not removed before they are sent to Google.

## Emergency-language flags — US10c

This section is the contract agreed by the team on 27 November 2026 (PR #38), now implemented in the Flask API and described in `docs/openapi.json`. The word patterns are in `backend/heatshield_api/services/emergency_service.py`; the database rules are in `models.py` and `sqlite_integrity.py`. The escalation is simulated: HeatShield never contacts 999, NHS 111 or any other service and gives no medical advice. A flag means "a person should read this now", not that an emergency exists, and no flag does not mean no emergency.

**When a flag is raised.** When a request is created, its description changes, or a `resolved` or `cancelled` request is reopened, the Flask API checks the description against fixed English word patterns in seven groups (unresponsive, seizure, breathing, confusion, heatstroke signs, chest pain, explicit emergency words), in the same transaction as the save. If a group matches and the request has no open flag, an open flag is stored with the matched group names (never the text). Changing only the priority, category or other fields does not run the check. The check works with the AI off or unavailable, and the AI cannot close or hide a flag. Each request has a `description_revision`, starting at 1 and increased by one whenever the description changes, so every flag and decision records which version of the text it covers.

**Request responses** gain two fields:

- `description_revision`: integer.
- `emergency`: `null`, or the latest flag: `id`, `status` (`open`, `escalated` or `dismissed`), `groups` (list of group names), `raised_for_revision`, `raised_at`, `closed_by`, `closed_at` and `closed_for_revision` (the last three `null` while open). Notes are never included in request responses.

`GET /api/requests` returns requests with an open flag first and accepts `emergency=open` to list only those.

**Flag history.** `GET /api/requests/{id}/emergency-flags` (`requests:read`) returns `{count, results}`: every flag for the request, newest first, with the fields above plus `note`. A deleted or unknown request returns `404 request_not_found`.

Both emergency-flag endpoints can return staff notes, so every response from them, including errors and authentication failures, has `Cache-Control: no-store`, as for request detail and duplicate review.

**Closing a flag.** `POST /api/emergency-flags/{id}/close` (`requests:write`) takes:

```json
{"outcome": "escalated", "note": "Phoned the resident and passed the details to the duty manager.", "expected_request_updated_at": "2026-11-27T10:15:00.000Z"}
```

`outcome` is `escalated` (staff record what they did outside the system) or `dismissed` (a false alarm). `note` is required for both, trimmed, 1–500 characters, with no NUL or unpaired Unicode surrogates (the same rule as the request description). The server records the staff identity, the time and the request's current `description_revision` as `closed_for_revision`; the client does not send a revision. Success returns `200` with the closed flag. Closing writes only the flag and an audit entry, in one transaction; the request and its `updated_at` do not change, so a pending AI suggestion stays valid. The audit entry never contains the note, and the note is never sent to the AI.

Errors use the usual shape: `400 invalid_request` (missing or unknown `outcome`, missing or invalid note or `expected_request_updated_at`, or an unknown field; `error.fields` says which), `401`/`403` as for other endpoints, `404 flag_not_found` or `404 request_not_found` (deleted request), `409 request_changed` if the request changed since staff read it, and `409 flag_not_open` if the flag was already closed.

**Operations blocked while a flag is open**, each with `409 emergency_review_required`, so an open flag cannot be hidden by another action:

- approving an AI suggestion for the request (checked inside the approval transaction);
- changing the request's status to `resolved` or `cancelled`;
- deleting the request.

Staff close the flag first; the request's priority, status and bookings are never changed because of a flag.

**Showing decisions.** The API exposes the revision each decision covers. The dedicated Django emergency interface is tracked in [PR #41](https://github.com/MateuszPro/heatshield-com6402/pull/41). Its display contract calls for a message when `closed_for_revision` differs from the request's current `description_revision`, for example "This decision covers description version 1; the current description is version 2."

**Details settled during implementation** (within the agreed contract):

- Approval checks the open flag as soon as the suggestion is confirmed to be pending and unchanged (`409 suggestion_not_pending` and `409 suggestion_changed` come first), before its other `409`s, because it is the most urgent problem for staff.
- A `PATCH` that would close the request (`resolved` or `cancelled`) and at the same time adds emergency wording to the description is refused with `409 emergency_review_required`, and nothing is saved, so a new flag cannot be hidden in the same step.
- The flag check comes after the existing `active_booking_conflict` check on `PATCH` and `DELETE`.
- On close, `409 flag_not_open` is reported before `409 request_changed`. Invalid IDs return `400 invalid_request`, as for other endpoints.
- Raising a flag is not audited (it is not a staff action); closing is audited as `emergency_flag.closed` with only `status` and `request_id`.

**Existing data (`hs_0005`).** The migration gives every existing request `description_revision = 1` and raises an open flag for each `open` or `in_progress`, undeleted request whose description matches the patterns frozen in the migration. Resolved, cancelled and deleted requests are not flagged; one that is reopened later is checked then. This backfill policy is the team's decision (proposal v3, agreed on 27 November 2026).

**Limitations.** The patterns are fixed English phrases matched as whole words, ignoring case, spacing and curly apostrophes. They miss other wording, misspellings and other languages, and they can flag text that only mentions a phrase (for example "no ambulance needed"). An open flag keeps the groups matched when it was raised; if the description changes before the flag is closed, staff must read the current text. A flag is a prompt for a person, not a diagnosis. Nothing notifies staff outside HeatShield: open flags are shown first in the list, and Django must display them.

**Confirmed by the Product Owner** (email, 30 November 2026): the seven wording groups are sufficient; some over-flagging is acceptable for the prototype because the limitation is recorded above; a short note is enough for both escalation and dismissal, with no additional staff role (dismissing uses `requests:write`, as implemented); and self-harm wording stays out of scope for this feature. No change to the patterns, the close request or its permission was needed. Further enhancements are kept in the Product Backlog.

## Errors, database integrity and privacy

Handled API and authorisation errors use the JSON structure:

```json
{"error": {"code": "centre_full", "message": "No places are available at this centre."}}
```

Validation errors may include an `error.fields` object. Common statuses are `400` for invalid input, `401` for authentication failures, `403` for insufficient permissions, `404` for missing records, `409` for conflicts, and `413 request_too_large` for oversized bodies. Unmatched URLs and unsupported HTTP methods use Flask's default behaviour; they do not have a guaranteed JSON error envelope.

Unexpected internal API failures use a generic HTTP 500 response:

```json
{"error": {"code": "internal_error", "message": "An internal error occurred."}}
```

Verified SQLite `SQLITE_BUSY` contention, including extended BUSY result codes, returns HTTP 503 after the existing transaction context has rolled back:

```json
{"error": {"code": "database_unavailable", "message": "Database temporarily unavailable. Please try again."}}
```

Classification uses the underlying SQLite exception's numeric result code, not its message or SQLAlchemy exception class alone. `SQLITE_LOCKED`, integrity violations, invalid SQL, read-only failures and programming errors remain internal failures. There are no automatic retries. Existing `503 auth_unavailable` and `503 ai_unavailable` responses are unchanged, as are business errors, authentication precedence and exception propagation in tests. Error responses never contain exception messages, SQL, connection details, credentials or resident/AI information.

The SQLite busy timeout remains five seconds. Django's API timeout is also five seconds, so network/processing overhead can cause the client to time out before observing the server's response. An end-to-end timeout budget remains a team integration decision; a client timeout must not be interpreted as proof that a write failed.

IDs are positive integers within SQLite's signed 64-bit range. SQLAlchemy ORM owns the Flask business schema. `db.py` provides application-context sessions and a transaction helper. Write operations acquire SQLite `BEGIN IMMEDIATE` before validation; read snapshots use explicit `BEGIN`. Foreign keys, database checks and a partial unique active-booking index support application validation. Audit records and duplicate reviews are immutable through SQLite triggers. Protected operations never require real resident data, and review or report output must not disclose resident-identifying information.

## Correlation and application diagnostics

Every completed HTTP request receives a fresh server-generated UUID4 in the `X-Request-ID` response header, including successful, rejected and failed requests and unmatched routes. All caller-supplied correlation identifiers are ignored, even when they look valid. Request-local state connects that response identifier with application diagnostics; the identifier never grants access or identifies a resident. Existing JSON response shapes are unchanged.

Application diagnostics use standard Python logging with structured `LogRecord` fields. One `request.completed` record contains `event`, `request_id`, `method`, `route` (the registered template or a safe unmatched-route marker), `status_code` and finite non-negative `duration_ms` measured with a monotonic clock. Failed requests can include `failure_category` and `sqlite_errorcode`. Categories are derived from actual failures and restricted to `sqlite_busy`, `database_integrity`, `database_operational`, `programming` and `internal_error`. A separate sanitised `request.failed` event records an unexpected failure before the error response is rendered. Completion events use INFO below HTTP 500 and ERROR for 500/503 responses; failure events use ERROR. Informational completion events are enabled under normal application configuration.

The application exception path is sanitised before Flask's default traceback logging could disclose private SQL parameters. Diagnostics exclude resident names, phone numbers, locations, descriptions, generated AI or staff review text, tokens, signing keys, raw request bodies/paths/query strings, SQL statements/parameters and raw exception messages. Sanitised diagnostic categories describe actual failures; arbitrary exception objects and tracebacks are not attached.

These operational diagnostics are separate from the immutable business audit trail and do not create business audit records. Dependency, deployment-server, reverse-proxy and collector logging remain separate responsibilities: configure their access, retention, formatting and privacy controls deliberately. The application does not claim to sanitise all external logging systems. See the [reliability architecture](architecture.md#reliability-and-private-diagnostics) and [verification commands](../README.md#tests-and-verification).

## API documentation and validation

`docs/openapi.json` describes the 36 implemented business/health operations,
including methods, parameters, public schemas, permission requirements and error
responses. Its server URL is relative to the current origin. The documentation
routes themselves are not business operations.

| Mode | Required configuration | Behaviour |
| --- | --- | --- |
| Disabled | `HEATSHIELD_API_DOCS=0`, or no eligible development configuration | Documentation URLs return 404 |
| Read-only | `HEATSHIELD_API_DOCS=1`, `HEATSHIELD_API_DOCS_INTERACTIVE=0` and Flask DEBUG or TESTING | Static contract and reference; Authorize and request execution disabled |
| Interactive | Both documentation flags set to `1`, explicit Flask DEBUG, direct loopback peer and accepted local Host | Authorize and Try it out for documented GET, POST, PATCH and DELETE operations |

The second flag is `HEATSHIELD_API_DOCS_INTERACTIVE`. TESTING does not replace
DEBUG for interactive mode. With DEBUG disabled, accidental interactive flags do
not open production documentation. To restore read-only behaviour, explicitly set
`HEATSHIELD_API_DOCS_INTERACTIVE=0` and restart Flask. To close documentation
completely, set both flags to `0` before restarting:

```bash
export HEATSHIELD_API_DOCS=0
export HEATSHIELD_API_DOCS_INTERACTIVE=0
```

Use explicit `0` values in the shell or `.env`; unsetting a shell variable can
allow `.env` to restore its previous enabled value. These settings do not grant
access to protected API endpoints.

Interactive requests must arrive directly from a loopback IP with a legitimate
local Host (`localhost`, a literal loopback IPv4 address, or bracketed IPv6
loopback, with an optional valid port). The server rejects malformed/external
hosts and forwarding headers; it does not trust `X-Forwarded-For`,
`X-Forwarded-Host` or `Forwarded` as evidence of local access. A supplied Origin
must match the actual local origin; proxy-rewritten request environments are
refused. Bind the server to loopback, never `0.0.0.0`/`::`. Do not use a public reverse proxy, shared tunnel or
deployed development server. These are local development safeguards, not a
replacement for production authentication or protection from privileged local
processes and browser extensions.

### Start an isolated local demonstration

From the repository root in Git Bash, activate the project's environment and
configure its private local settings as described in the [README](../README.md#local-settings).
The signing secret must match Django's; do not print it or put it in a command.
Use a dedicated development Django database containing existing, active staff
accounts with the intended groups. The following command creates a new temporary
Flask database, leaving the demonstration/business database untouched:

```bash
source .venv/Scripts/activate
export HEATSHIELD_API_DOCS=1
export HEATSHIELD_API_DOCS_INTERACTIVE=1
python - <<'PY'
from pathlib import Path
from tempfile import mkdtemp
from backend.heatshield_api import create_app

path = Path(mkdtemp(prefix="heatshield-swagger-")) / "fictional.sqlite3"
app = create_app({
    "DATABASE": str(path), "DEBUG": True, "PROPAGATE_EXCEPTIONS": False,
})
print(f"Fictional Swagger database: {path}")
app.run(host="127.0.0.1", port=5000, use_debugger=False, use_reloader=False)
PY
```

Keep that terminal running and open `http://127.0.0.1:5000/api/docs/`. The notice
states that calls execute against this local API, write operations change the
selected development database, only fictional data is permitted and the interface
is not for production. The static `/api/openapi.json` link remains usable when UI
assets are unavailable. Stop the process with Ctrl+C after the demonstration;
no automatic deletion or migration of existing databases is performed.

### Obtain a staff token privately

In a second Git Bash terminal, use the same environment and private Django
settings. Authenticate an **existing** staff account through Django and call its
existing token issuer:

```bash
source .venv/Scripts/activate
DJANGO_DEBUG=true python frontend/manage.py shell --interface python -c '
from getpass import getpass
from django.conf import settings
from django.contrib.auth import authenticate
from django.core.exceptions import PermissionDenied
from config.api_tokens import issue_api_token

if not settings.DEBUG:
    raise PermissionDenied("Local development only.")
user = authenticate(
    username=input("Existing staff username: "),
    password=getpass("Password: "),
)
print(issue_api_token(user))
'
```

The password is not echoed. The JWT is deliberately shown only in this private
terminal for copying into Swagger's **Authorize** field; paste the token alone,
without a `Bearer ` prefix. Close the authorisation dialog before recording any
evidence. Do not redirect output to a file, store it in shell variables/history,
print it in diagnostic logs, or include it in screenshots. Close the private
terminal after use. This procedure creates no users or permissions and introduces
no token-generation HTTP endpoint.

`issue_api_token()` checks active staff status and derives claims from the stored
groups listed under [authentication](#authentication-and-authorisation), rather
than accepting an arbitrary subject or permission list. A superuser receives no
implicit API claims. HS256, the `heatshield-django` issuer, `heatshield-flask`
audience and five-minute lifetime are unchanged. Request viewers may read;
request editors may create/update/delete. Booking operations need their separate
booking claims. The summary requires both read claims, demand requires
`requests:read` and occupancy requires `bookings:read`. Missing, invalid or expired
tokens return 401; a valid token without an operation's required permission
returns 403. An expired token must be replaced through the same private procedure.

### Exercise successful and rejected operations

Use the same temporary API instance throughout:

1. Execute `GET /api/health` with Try it out: expect 200 and `{"status":"ok"}`.
2. Before authorising, execute `GET /api/requests`: expect 401.
3. Authorise an existing request editor. Execute `POST /api/requests` with the
   fictional example in this document: expect 201, a request ID and `Location`.
4. Retrieve that ID using `GET /api/requests/{id}`: expect 200 and the public
   request representation. Record the list/count before rejection checks.
5. Submit `{}` to `POST /api/requests`: expect 400. Retrieve the list again and
   confirm the records/count are unchanged.
6. Use Authorize's Logout control, obtain a token for an existing account with
   only `HeatShield Request Viewers`, and authorise it. The same create attempt
   returns 403; reading the list still works and confirms no additional record.
7. Log out of Swagger authorisation again. A protected read returns 401. A page
   reload also starts without the token; public health remains available.

The automated tests additionally verify persisted database/audit state after
rejections. AI review still requires the existing staff decision, safety gates
and current version; approval never creates a booking. Swagger does not bypass
booking capacity, closure, request lifecycle, validation or transaction rules.

### Browser security and asset provenance

Interactive mode serves the pinned Swagger UI **5.34.1** JavaScript/CSS locally
under `/api/docs/assets/`. The [asset manifest](../backend/heatshield_api/swagger/vendor/swagger-ui-dist-5.34.1/integrity.json)
records the official npm source, package SHA-512 integrity and per-file hashes.
The Apache-2.0 licence, upstream notice and bundled dependency licence notices are
retained alongside the assets. JavaScript and CSS remain byte-identical to the
official package; `.gitattributes` prevents checkout newline conversion from
breaking their hashes/SRI. Only trailing horizontal whitespace on four lines of
the bundled dependency licence notice is normalised. Its legal text and line
endings are unchanged, and the manifest records both upstream and normalised
hashes plus the exact reversible edit. Bearer credentials are never sent to
third-party origins or asset requests. Read-only mode retains its pinned CDN assets and hides all token
entry controls. Both modes retain the JSON download and graceful asset-failure
message.

The request policy allows only the checked-in specification and documented
same-origin operations/methods; query-string configuration overrides and external
OpenAPI URLs are disabled. Bearer headers are removed from public health and
contract requests. Swagger fetch executions use `credentials: "omit"` and reject
redirects. This applies to the Swagger transport; ordinary browser navigation
and browser-managed asset loading retain the browser's cookie policy. External
validation is disabled and authorisation is not persisted. The interactive UI
hides generated curl snippets so credentials do not appear in demonstration
screenshots. Do not capture the Authorize dialog or browser Network headers.

CSP retains nonce-protected initialisation, same-origin connections, restricted
script sources, blocked framing/objects/base/form actions, and no unsafe script
evaluation. Documentation responses use `Cache-Control: no-store`,
`X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.
Use a trusted, isolated browser profile without unnecessary extensions when
entering a staff token. Application CSP constrains application-owned scripts and
connections; it cannot control privileged browser extensions, inspection tools
or other local software that can read browser memory. Do not assume that CSP or
in-memory authorisation makes an untrusted browser safe for credentials.
Application-controlled diagnostics continue to exclude tokens, request bodies and
resident information; external server/browser logging remains an operator
responsibility. Do not expose the development server through a public proxy even
when request-origin checks are enabled.

### Reproduce documentation verification

Install the existing development requirements and use Node.js **24.17.0**, matching
the CI runtime, for the JavaScript policy tests. The built-in Node test runner
needs no npm dependency installation. From the repository root:

```bash
python -m pytest tests/test_api_documentation.py tests/test_interactive_documentation.py tests/test_swagger_contract.py tests/test_openapi_contract.py tests/test_security_jwt_claims.py -q -W error -p no:cacheprovider
node --test tests/swagger_request_policy.test.cjs
python -m openapi_spec_validator docs/openapi.json
python -m ruff check --no-cache .
python scripts/check_format.py
python scripts/check_security.py
python frontend/manage.py check
git diff --check
```

The Python tests use isolated fictional databases. The JavaScript tests execute
the shipped Swagger transport and request policy with fictional credentials,
including real local redirect receivers. Browser interaction must still be
verified separately: HTML assertions alone do not establish UI behaviour.

For **two Trello evidence screenshots**, capture (1) the interactive notice and
fictional successful/rejected operation responses after closing Authorize, and
(2) the terminal's actual documentation/security/contract verification results.
Keep tokens, signing secrets, passwords and real resident information out of both.
Record actual browser, peer-review and hosted-CI outcomes only after they occur;
local verification does not establish those external approvals.

## Team integration boundaries

- **Jude:** Django uses request and booking endpoints through server-side clients. Django interface updates for request deletion, booking cancellation, centre closure, manual reassignment, duplicate reviews and reporting are owned by the frontend developer. Interface verification includes clear error and no-body HTTP 204 handling.
- **Mateusz:** Flask booking, centre, audit, schema integrity, duplicate-review and reporting contracts, with associated tests and documentation.
- **Andre:** AI suggestions and staff review. `POST /api/ai/suggestions` (US08a, US08b) saves a pending suggestion, two read endpoints list and show saved suggestions, and staff edit, approve or reject them (US08b part 2). As agreed by the team on PR #23, approval will not create a booking: staff book separately through the existing `POST /api/bookings`, so booking rules and transactions stay in the booking service.

All test inputs, API examples and recordings use fictional project data. Keep actual PR, CI, code-review and AI-use evidence in the appropriate assessment artefacts.
