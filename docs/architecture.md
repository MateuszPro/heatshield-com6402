# HeatShield — application architecture

HeatShield separates its staff interface, REST API, business rules and persistence. Django handles authenticated staff interaction; Flask enforces domain rules and owns the business records. Both applications use Python and maintain **separate SQLite databases**.

```mermaid
flowchart TD
    Browser[Staff browser] -->|Django session and CSRF-protected forms| Django[Django views and templates]
    Django -->|Django ORM| Users[(Django SQLite: users, groups and sessions)]
    Django -->|HTTP JSON, short-lived staff JWT| Routes[Flask Blueprints and authentication]
    Routes --> Logic[Request validation and domain services]
    Logic -->|SQLAlchemy ORM and transaction helper| Data[(Flask SQLite: business records)]
    Migrations[Alembic: explicit versioned upgrades] -->|Validated schema and data migration| Data
```

## Application layers

**Presentation — Django.** `frontend/config/views.py`, forms and templates provide staff login, support-request list/search/detail/status updates, centre availability and a booking form. `frontend/config/api.py` and `frontend/config/flask_client.py` communicate with Flask server-side. Django does not access the business database directly.

**Transport and authorisation — Flask.** `backend/heatshield_api/__init__.py` creates the application and registers separate route Blueprints. `auth.py` verifies the JWT issuer, audience, signature, expiry, subject and required permission. The route modules validate JSON, IDs and filters, then call the relevant business operation. Request creation, modification and deletion logic resides in `routes/requests.py`; service classes handle bookings, centres, duplicate reviews, reporting and auditing.

**Domain operations — services.** `booking_service.py` validates request eligibility, centre state, available places, booking uniqueness, cancellation and manual reassignment. `centre_service.py` calculates availability and closes centres. `duplicate_service.py` evaluates possible duplicate requests and persists staff decisions. `report_service.py` produces consistent aggregate counts. `audit_service.py` and `request_audit_service.py` record authorised changes without sensitive resident values.

**Persistence — SQLAlchemy.** `models.py` defines `SupportRequest`, `CoolingCentre`, `Booking`, `AuditLog`, `DuplicateReview` and `AiSuggestion` with their relationships and database constraints. `db.py` provides one engine per Flask application, application-context sessions, startup schema checks and transactional helpers. `sqlite_integrity.py` defines triggers that prevent modification or deletion of audit and duplicate-review records. Alembic manages explicit schema upgrades separately from application startup.

## Authentication and data access

Django provisions active staff accounts with explicit request and booking groups. It signs five-minute HS256 JWTs for server-to-server requests; Flask verifies them independently. Request read/write permissions and booking read/write permissions are separate. Aggregate reports require both `requests:read` and `bookings:read`. The browser does not receive the shared signing secret or staff API token.

The Django database stores authentication-related information. The Flask database stores fictional support requests and resources. Audit entries use the verified staff identifier from the JWT; they do not require a foreign key to Django's user table.

## Booking consistency

A booking reserves **one place for one simulated heatwave session**. Booking creation requires a visible `cooling_space` request in `open` or `in_progress` status, an open centre with capacity, and no other active booking for the same request. An active booking must be cancelled before the request can be deleted, marked `resolved`/`cancelled` or changed to another category.

Writes use SQLAlchemy sessions and SQLite `BEGIN IMMEDIATE` before validation reads. This coordinates capacity checks, closure, reassignments, request changes and audit writes across independent connections. A partial unique index prevents more than one active booking per request. Business changes and audit records commit together; failure rolls back the operation. Reports and duplicate candidate lists use consistent read snapshots.

Closing a centre marks it unavailable and flags active bookings for manual reassignment. A move validates that the selected destination is different, open and has free capacity; the existing booking ID is retained. Cancelled bookings do not consume capacity.

Opening hours are informational. The stored minute pair does not determine
whether a centre is operationally open, and booking services do not compare it
with the current clock. Three non-unique indexes support active bookings by
centre, all booking history by request and the reassignment queue. They retain
the existing partial unique index and all booking rules. The
[benchmark record](booking-index-green.md) documents actual bound SQL, measured
benefits, storage/write costs and planner limitations.

## Database schema and operational boundaries

Flask startup creates the schema from SQLAlchemy metadata for a database with no schema objects. For an existing business database it validates tables, indexes, constraints and immutable-history triggers against the declared model. An incompatible database fails startup without automatic repair or modification. Schema evolution therefore requires an explicit data-preservation plan.

Request records have an internal `deleted_at` marker; soft-deleted requests are excluded from ordinary request results and cannot be booked. Audit and duplicate-review records remain immutable. Report counts contain no resident names, telephone numbers, descriptions or identifying locations.

Phase 1 adds named checks for centre capacity and request choices:

| Database rule | Constraint |
| --- | --- |
| `capacity` has SQLite integer storage and is non-negative | `ck_cooling_centres_capacity` |
| Request status is `open`, `in_progress`, `resolved` or `cancelled` | `ck_support_requests_status` |
| Request priority is `low`, `medium`, `high` or `urgent` | `ck_support_requests_priority` |

Existing `NOT NULL` requirements and defaults remain in place. API validation
provides useful errors and enforces operational rules before writes; database
constraints also protect direct SQL and other write paths. Neither replaces
the service-layer capacity checks, authorisation or transactional audit logging.

SQLite type affinity can convert whole numeric values such as `10.0`, `'10'`
and `'10.0'` into integer storage. An `INTEGER` declaration alone also permits
other storage classes. The capacity check therefore tests `typeof(capacity)`
after affinity, rejecting fractional values and non-numeric text while retaining
legitimate integer storage. API input validation remains a separate contract.

Structured opening hours replace the `opening_hours` text column with nullable
`opens_at_minutes` and `closes_at_minutes` integers. The named pair constraint
requires both NULL or both present; each value's named check requires integer
storage after SQLite affinity and a range of 0–1439 inclusive. ORM parsing and
formatting retain constructor/setter compatibility, optional blank input and
ordinary, overnight and equal times. Equal times are not interpreted as either
closed or open all day. The public `opening_hours` string/NULL is derived;
internal minute columns are not exposed to Flask API or Django consumers.

## Normalisation assessment

The assessment follows the attributes and dependencies required by the current
application. Every entity has a single-column primary key, so there are no
partial dependencies on a composite primary key. Historical observations and
document payloads are distinguished from duplicated current business facts.

| Entity | First Normal Form | Second Normal Form | Third Normal Form |
| --- | --- | --- | --- |
| `SupportRequest` | One request per row with scalar resident, location and workflow fields; no repeating groups. | Fields depend on the request ID. | Current request facts depend on that request; no guaranteed town/area dependency justifies a new location table. |
| `CoolingCentre` | The composite display string is replaced by two atomic minute values, allowing each time to be validated. | Name, location, capacity and operational state depend on the centre ID. | Availability and formatted hours are derived, avoiding duplicated stored facts. |
| `Booking` | One request/centre assignment per row with scalar status and reassignment flag. | Fields depend on the booking ID. | Foreign keys reference requests and centres without copying their descriptive data. Reassignment is workflow state, not a copy of current centre closure. |
| `AuditLog` | One event per row; before/after JSON is an intentionally retained document payload, not a relational list used for filtering. | Fields and snapshots depend on the event ID. | Actor, action and snapshots describe the historical event; decomposing them into current records would lose its meaning. |
| `DuplicateReview` | One canonical pair/version decision per row; no repeating groups. | The decision depends on the complete pair/version identity as well as its surrogate ID. | Request versions preserve what staff reviewed; they are historical observations rather than redundant current request values. |
| `AiSuggestion` | One recommendation per row; JSON missing-information output is a document payload rather than separately queried entities. | Recommendation and review attributes depend on the suggestion ID. | Original AI output and subsequent staff edits/decisions are distinct historical facts, not unnecessary duplication. |

Structured hours address the confirmed requirement to store and validate the
two clock values independently. A display string alone is not universally a
normalisation defect; its composite meaning matters here. The application needs
one optional opening/closing pair per centre, so a separate hours table or
weekly schedule would add complexity without an established requirement.
The JSON payloads are intentional document boundaries; relational queries over
their individual items would require a separate design review. No other entity
requires decomposition for the current workflows.

## Versioned integrity upgrade

The revision chain is `hs_0001` (five-table baseline), `hs_0002` (AI suggestions),
`hs_0003` (Phase 1 constraints), `hs_0004` (structured hours and booking
indexes), then `hs_0005` (US10c emergency flags). The released `hs_0001`–`hs_0003` definitions remain
unchanged. The integrity migration validates the exact historical schema and
records before modifying it; incompatible capacities or request choices are
reported without rounding, replacement or deletion.

For `hs_0003`, the Alembic environment owns one `BEGIN IMMEDIATE` transaction through the
revision update. Foreign keys remain enabled. Untyped temporary copies preserve
stored values while referencing child tables are removed before their parents.
Parents are recreated and restored before children. Audit logs remain in place;
duplicate reviews and AI suggestions are restored verbatim. Verification covers
all six entities, SQLite storage types, primary keys, relationships, timestamps,
indexes, triggers and the support-request autoincrement sequence, including
previously deleted high IDs. Only the intended capacity and request-choice
constraints change. Any failure rolls back schema, data and revision changes.

The combined `hs_0004` revision validates the complete frozen `hs_0003` schema,
including all indexes and triggers, before writes. Historical hours are checked
as full stored bytes: only NULL or exact ASCII `HH:MM-HH:MM` text is accepted.
This rejects embedded NULs and trailing content that the historical SQLite text
constraint could accept, as well as invalid UTF-8; no trimming or repair occurs.
Every supported string must reconstruct exactly after conversion to minutes.

Untyped temporary snapshots verify all six entities. Only bookings and cooling
centres are rebuilt: bookings are removed first, and centres are restored first.
Foreign keys remain enabled. Existing indexes, triggers, unrelated values and
storage types, relationships, audit/review/AI history and autoincrement metadata
are preserved. The three booking indexes are created after record restoration.
Validation, rebuilding, index creation and the Alembic marker share one
`BEGIN IMMEDIATE` transaction; any failure rolls them back together.

Registration recognises exact frozen unversioned `hs_0001` through `hs_0005`
schemas and assigns the matching revision. It rechecks schema and integrity
under the write lock before stamping. Unknown schemas remain rejected; an
old schema must not be stamped at the current head to bypass an upgrade.

Operators must stop writers, make and verify a SQLite backup, rehearse on a
separate copy, then explicitly upgrade and verify the selected database. The
migration requires a durable journal and space for temporary copies. Custom
schemas, incompatible historical data and automatic downgrades require a
separate reviewed plan. See the [README procedure](../README.md#versioned-flask-database-migrations)
and [persistence decision](decisions/sqlalchemy-orm.md). Successful isolated
tests do not establish that the demonstration database has been migrated.
`hs_0005` (US10c) follows `hs_0004` in the same way. It validates the frozen
`hs_0004` schema, then rebuilds support requests to add `description_revision`
(1 for every existing request, with a named check); bookings, duplicate reviews
and AI suggestions are rebuilt with it because they reference support requests.
Audit logs and cooling centres are not rebuilt. It creates `emergency_flags`
with its indexes and immutability triggers and raises an open flag for each
open or in-progress, undeleted request whose description matches the word
patterns frozen in the migration (group names only, no audit entries). The
same record, storage-type, sequence and rollback checks apply.

## Integrity verification

The tests exercise direct SQLite inserts and updates independently of API input
validation, plus populated migrations, historical registration, schema equality
and rollback after injected failures. The [README verification record](../README.md#tests-and-verification)
records the RED, GREEN and independent targeted results.

The root `pytest.ini` sets `testpaths = tests` for default pytest discovery.
It does not configure database isolation or run the Django suite; existing
fixtures provide temporary databases and Django retains its separate test runner.

## Current implementation scope

The Flask API supports health, requests, centres, bookings, duplicate reviews, reporting and staff-reviewed AI suggestions. The integrity, structured-hours and booking-index changes preserve API contracts and Django workflows. Approving an AI suggestion still does not create a booking; staff use the separate booking API and its current availability checks.

The SQLite design is appropriate for the assessed local prototype. It is not a claim of high-throughput production scalability. Swagger documentation is available only with explicit local debug/testing opt-in and cannot execute requests.
