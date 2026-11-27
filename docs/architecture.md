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

## Versioned integrity upgrade

The revision chain is `hs_0001` (five-table baseline), `hs_0002` (AI suggestions),
then `hs_0003` (Phase 1 constraints). The released earlier definitions remain
unchanged. The integrity migration validates the exact historical schema and
records before modifying it; incompatible capacities or request choices are
reported without rounding, replacement or deletion.

The Alembic environment owns one `BEGIN IMMEDIATE` transaction through the
revision update. Foreign keys remain enabled. Untyped temporary copies preserve
stored values while referencing child tables are removed before their parents.
Parents are recreated and restored before children. Audit logs remain in place;
duplicate reviews and AI suggestions are restored verbatim. Verification covers
all six entities, SQLite storage types, primary keys, relationships, timestamps,
indexes, triggers and the support-request autoincrement sequence, including
previously deleted high IDs. Only the intended capacity and request-choice
constraints change. Any failure rolls back schema, data and revision changes.

Registration recognises exact unversioned `hs_0001`, `hs_0002` and current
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

## Integrity verification

The tests exercise direct SQLite inserts and updates independently of API input
validation, plus populated migrations, historical registration, schema equality
and rollback after injected failures. The [README verification record](../README.md#tests-and-verification)
records the RED, GREEN and independent targeted results.

The root `pytest.ini` sets `testpaths = tests` for default pytest discovery.
It does not configure database isolation or run the Django suite; existing
fixtures provide temporary databases and Django retains its separate test runner.

## Current implementation scope

The Flask API supports health, requests, centres, bookings, duplicate reviews, reporting and staff-reviewed AI suggestions. Phase 1 changes database integrity without changing API contracts or Django workflows. Approving an AI suggestion still does not create a booking; staff use the separate booking API and its current availability checks.

The SQLite design is appropriate for the assessed local prototype. It is not a claim of high-throughput production scalability. Swagger documentation is available only with explicit local debug/testing opt-in and cannot execute requests.
