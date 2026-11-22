# HeatShield architecture

HeatShield has two Python applications. Django serves the staff interface; Flask owns the REST API and business records. They exchange JSON over HTTP, with HTTPS required by the Django client for remote API destinations. The browser does not receive Flask signing secrets or staff API tokens.

```mermaid
flowchart LR
    Staff[Staff browser] -->|Session cookie and CSRF-protected forms| Django[Django staff interface]
    Django -->|Django ORM| Auth[(Django SQLite database: users, groups, sessions)]
    Django -->|HTTP/JSON with signed staff JWT| Flask[Flask Blueprints and permission checks]
    Flask --> Rules[Request validation and business services]
    Rules -->|Parameterized SQL and transactions| Business[(Flask SQLite database: requests, centres, bookings, reviews, audit)]
```

## Responsibilities and data ownership

- **Django:** login/logout, request list/search/filtering, request details and status updates, centre availability and the cooling-space booking form. `config.api` and `config.flask_client` make server-side API calls. Django's database contains authentication data, not business records.
- **Flask:** the application factory registers focused Blueprints. Routes validate JSON, query parameters and IDs, enforce permissions and return the existing API representations. Request creation/update logic remains in its route module; booking, centre, duplicate-review and reporting operations use focused service classes. This is the current separation, not a claim that every route is a thin controller.
- **Business storage:** Flask's `get_db()` supplies a SQLite connection per application context, with foreign keys enabled. Parameterized SQL is used directly rather than a Flask ORM. Startup applies versioned Flask migrations; Django migrations manage only the separate authentication database.

## Authentication and consistency

Django checks authenticated, active staff accounts and explicit request/booking groups before issuing five-minute HS256 JWTs. The request and booking wrappers issue only their resource permissions; the general issuer combines explicitly granted permissions. Flask verifies the signature, issuer, audience, expiry, subject and permission claims for every protected call. Superuser status does not bypass group membership. Reports require both request-read and booking-read permissions.

Booking creation checks request eligibility, centre openness, free capacity and the absence of another active booking. Booking, centre, request-update and duplicate-review writes use `BEGIN IMMEDIATE` to serialize their checks and changes; foreign keys and a unique active-booking index add database protection. Closure, reassignment, cancellation and request updates share the relevant booking restrictions. Duplicate reviews preserve immutable decisions against exact request versions. Reports use one explicit read snapshot for consistent aggregates.

Audited changes and their events use the same connection and transaction. An audit failure rolls back the business change and all events from that operation. The audit helper takes the verified staff identity and permits only approved values; resident names, phone numbers, locations and tokens are excluded. Request creation is not currently audited, and no-op/rejected operations do not create success events.

## Decisions and trade-offs

- **Separate applications and databases** make staff identity and business ownership clear, but require two processes, shared configuration and explicit handling of API failures. A Django database transaction cannot make a remote Flask operation atomic.
- **SQLite and direct SQL** keep setup small and transactions visible for this project. SQLite permits one writer at a time; sustained multi-user write traffic would need measurement and a database/deployment review. Existing locking and concurrency tests establish correctness for the implemented operations, not unlimited scalability.
- **Short-lived signed tokens** avoid a Django database lookup on every Flask call. Both servers must protect the shared secret; a token reflects group membership when issued and can remain valid until expiry.
- **Explicit validation and contracts** are readable with the current endpoint set. Maintaining route checks, the [API guide](api.md) and [OpenAPI specification](openapi.json) together needs automated contract tests to detect drift. No runtime schema framework or Blueprint refactor is required.

AI approval, external LLM/weather integrations and duplicate-review/reporting UI controls are not implemented. The existing API guide separates their future scope from implemented endpoints. Local Swagger UI is read-only and opt-in for development/testing; it does not replace authentication or expose an additional business workflow.
