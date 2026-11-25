# HeatShield — application architecture

HeatShield separates its staff interface, REST API, business rules and persistence. Django handles authenticated staff interaction; Flask enforces domain rules and owns the business records. Both applications use Python and maintain **separate SQLite databases**.

```mermaid
flowchart TD
    Browser[Staff browser] -->|Django session and CSRF-protected forms| Django[Django views and templates]
    Django -->|Django ORM| Users[(Django SQLite: users, groups and sessions)]
    Django -->|HTTP JSON, short-lived staff JWT| Routes[Flask Blueprints and authentication]
    Routes --> Logic[Request validation and domain services]
    Logic -->|SQLAlchemy ORM and transaction helper| Data[(Flask SQLite: business records)]
```

## Application layers

**Presentation — Django.** `frontend/config/views.py`, forms and templates provide staff login, support-request list/search/detail/status updates, centre availability and a booking form. `frontend/config/api.py` and `frontend/config/flask_client.py` communicate with Flask server-side. Django does not access the business database directly.

**Transport and authorisation — Flask.** `backend/heatshield_api/__init__.py` creates the application and registers separate route Blueprints. `auth.py` verifies the JWT issuer, audience, signature, expiry, subject and required permission. The route modules validate JSON, IDs and filters, then call the relevant business operation. Request creation, modification and deletion logic resides in `routes/requests.py`; service classes handle bookings, centres, duplicate reviews, reporting and auditing.

**Domain operations — services.** `booking_service.py` validates request eligibility, centre state, available places, booking uniqueness, cancellation and manual reassignment. `centre_service.py` calculates availability and closes centres. `duplicate_service.py` evaluates possible duplicate requests and persists staff decisions. `report_service.py` produces consistent aggregate counts. `audit_service.py` and `request_audit_service.py` record authorised changes without sensitive resident values.

**Persistence — SQLAlchemy.** `models.py` defines `SupportRequest`, `CoolingCentre`, `Booking`, `AuditLog` and `DuplicateReview` with their relationships and database constraints. `db.py` provides one engine per Flask application, application-context sessions, startup schema checks and transactional helpers. `sqlite_integrity.py` defines triggers that prevent modification or deletion of audit and duplicate-review records.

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

## Current implementation scope

The Flask API includes 18 documented operations for health, requests, centres, bookings, duplicate reviews and reporting. Django exposes the staff-facing request and booking forms. The AI recommendation/approval workflow and additional Django controls for some backend operations are separate team responsibilities.

The SQLite design is appropriate for the assessed local prototype. It is not a claim of high-throughput production scalability. Swagger documentation is available only with explicit local debug/testing opt-in and cannot execute requests.
