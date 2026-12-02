# HeatShield — application architecture

HeatShield separates its staff interface, REST API, business rules and persistence. Django handles authenticated staff interaction; Flask enforces domain rules and owns the business records. Both applications use Python and maintain **separate SQLite databases**.

```mermaid
flowchart TD
    Browser[Staff browser] -->|Django session and CSRF-protected forms| Django[Django views and templates]
    Django -->|Django ORM| Users[(Django SQLite: users, groups and sessions)]
    Django -->|HTTP JSON, short-lived staff JWT| Routes[Flask Blueprints and authentication]
    Routes --> Logic[RequestService and other domain services]
    Logic --> Responses[Explicit public response mappings]
    Logic -->|SQLAlchemy ORM and transaction helper| Data[(Flask SQLite: business records)]
    Migrations[Alembic: explicit versioned upgrades] -->|Validated schema and data migration| Data
```

## Application layers

**Presentation — Django.** `frontend/config/views.py`, forms and templates provide staff login, support-request list/search/detail/status updates, centre lifecycle management, availability, booking creation, centre closure and manual reassignment. `ai_review.py` provides generation, editing, approval and rejection when `HEATSHIELD_AI_REVIEW_ENABLED` is explicitly enabled. The API clients communicate with Flask server-side; Django does not access the business database directly.

**Transport and authorisation — Flask.** `backend/heatshield_api/__init__.py` creates the application and registers separate route Blueprints. `auth.py` verifies the JWT issuer, audience, signature, expiry, subject and required permission. Routes parse HTTP bodies, IDs and query parameters, enforce permissions and render responses, status codes and headers. Expected application errors use a small shared response helper; database and unexpected failures propagate to transaction rollback. Request detail now belongs to the request blueprint and retains its existing `Cache-Control: no-store` policy.

**Domain operations — services.** `request_service.py` owns request creation, retrieval, filtering/search, updates and soft deletion, including business validation, booking restrictions, versions and transactional audit recording. `request_validation.py` holds request value/filter rules, using shared runtime choices from `request_values.py`. `booking_service.py` validates request eligibility, centre state, available places, booking uniqueness, cancellation and manual reassignment. `centre_service.py` owns creation, partial updates, closure, reopening and archival, with availability derived from active bookings. `centre_validation.py` validates centre fields and archive filters without HTTP dependencies. `duplicate_service.py` evaluates possible duplicate requests and persists staff decisions. `report_service.py` produces consistent aggregate counts. `audit_service.py` and `request_audit_service.py` record authorised changes without sensitive resident values; their approved-event policies remain independent so wider runtime choices cannot silently widen durable audit content.

**Public representations.** `representations.py` explicitly names the public fields for requests, bookings, centres and duplicate reviews. API responses no longer discover fields from ORM columns or depend on exclusion lists. Internal `deleted_at` and opening-minute columns remain private; `opening_hours`, availability and history-only `is_current` retain their existing representations; centre `is_archived` is deliberately derived from its private deletion timestamp. The model `as_dict()` methods remain available for internal compatibility but are not used at these API boundaries. AI responses retain their separate explicit mapping and historical-text redaction.

**Shared infrastructure.** Framework-independent modules under `backend/` provide ordinary UTC timestamps, monotonically increasing versions, signing-key validation and SQLite writer configuration. They import without initialising Flask or SQLAlchemy. Supported writer callers retain transaction ownership, SQL functions and maintenance durability settings. Pure ID validation lives below routes; route compatibility imports preserve existing consumers. Dependency direction is routes → services → persistence and neutral utilities; services do not import routes.

**Persistence — SQLAlchemy.** `models.py` defines `SupportRequest`, `CoolingCentre`, `Booking`, `AuditLog`, `DuplicateReview`, `AiSuggestion` and `EmergencyFlag` with their relationships and database constraints. `db.py` provides one engine per Flask application, application-context sessions, startup schema checks and transactional helpers. `sqlite_integrity.py` defines triggers that protect audit records, duplicate-review decisions and closed emergency flags. Alembic manages explicit schema upgrades separately from application startup.

## Authentication and data access

Django provisions active staff accounts with explicit request and booking groups. It signs five-minute HS256 JWTs for server-to-server requests; Flask verifies them independently. Request read/write permissions and booking read/write permissions are separate. The demand report requires `requests:read` and the occupancy report requires `bookings:read`. The combined summary and its CSV export require both. The normal Django staff interface does not expose the shared signing secret or staff API token to the browser. Explicit local interactive Swagger is a separate developer tool: a developer manually supplies a short-lived staff token, never the signing secret.

The Django database stores authentication-related information. The Flask database stores fictional support requests and resources. Audit entries use the verified staff identifier from the JWT; they do not require a foreign key to Django's user table.

`backend/signing_keys.py` rejects missing, blank, non-string, unencodable, short
and documented placeholder shared keys without including their values in errors.
HS256 keys must contain at least 32 UTF-8 bytes; validation does not trim or change
the signing key. Length is only a minimum configuration check, not proof of
entropy: use independently generated random Django and shared API keys. Flask
validates before database initialisation and again before token verification.
Only explicit `TESTING=True` permits short fictional Flask keys; DEBUG is not a
bypass. Django validates before issuance with no testing bypass. Invalid tokens
retain 401, valid but insufficient permissions retain 403, and unavailable
authentication configuration retains the generic 503 response.

`request_limits.py` supplies a default 32,768-byte body limit, configurable with
`HEATSHIELD_MAX_CONTENT_LENGTH`. Startup and runtime configuration must be a
positive integer or decimal string; the validated integer is assigned to the
request-local Flask limit before reading. Enforcement follows authentication and
permissions, covering protected writes even when a route ignores its body.
Oversized bodies return JSON 413 `request_too_large`; field validation within
the transport limit retains endpoint-specific 400 errors. The tested largest
valid escaped-Unicode request is 27,752 bytes, leaving headroom within the
default without removing field-length limits.

For server-terminated streams, reads are bounded to the limit plus one byte,
including short reads and absent `Content-Length`. A valid buffered body receives
its measured length before normal Flask parsing. Without declared length or
trusted termination, Werkzeug's safe empty-stream fallback remains; the
application does not attempt an unbounded read. Proxy/WSGI framing, read timeouts
and transport resource limits remain deployment responsibilities.

The shared Unicode validator rejects NUL and text that cannot be encoded as
UTF-8 before persistence. It covers request values/searches, generated AI text
and missing-information items, and staff AI edits/rejection reasons. Client
errors remain 400; invalid generated output is 502 `ai_invalid_response`.
Endpoint-specific blank/null rules and maximum lengths remain separate. Polish
and other international names, punctuation, emoji and supported multiline text
are preserved. No blanket ASCII/control-character policy or repair of historical
values is implied. Explicit response mappings and audit allowlists prevent
future ORM fields from becoming public merely because they are mapped.

## Read-only audit retrieval

The audit blueprint authenticates each read before parsing the query. The
reader opens an explicit SQLite read transaction using the existing SQLAlchemy
session. Listing performs a filtered count and, when the offset has matches,
one bounded projection of metadata. Detail uses a single primary-key lookup
with bounded snapshot columns. Both queries operate solely on `audit_logs`.
Each request sees committed history independently of the current state of any
referenced business record.

A deterministic connection function normalises supported historical times to
sortable UTC strings at microsecond precision. This lets differently formatted
timestamps share a chronology. The existing indexes cannot supply that
normalised ordering. On a synthetic history of 2,400 events, SQLite used the staff
index for staff equality and the composite entity index for entity type and
record ID. The page queries required a temporary sort. Counts and later offsets
can therefore cost more as history grows. Schema and writer transactions use
the existing migration and immutability protections.

The shared policy in `backend/audit_values.py` defines actions and permitted
values for the writer and reader. The historical representation bounds input,
validates both states and checks the disclosed pair against the writer's state
requirements. A well-formed historical staff ID can be displayed independently
of the Django account's current existence.
Django checks each response page against the requested filters and the verifiable
ordering before rendering it. For tied timestamps, visible IDs must descend,
including across intervening rows with unavailable IDs. Django rejects an
inconsistent page in full.
Flask application diagnostics use the existing server request ID and route template.
The bundled Django and Werkzeug logging paths replace audit URLs with the
route family and HTTP status.
Configure deployment access logs to omit query strings, raw paths and
Authorization headers for the audit namespace.

## Local API documentation boundary

`routes/documentation.py` owns documentation access and protected local asset
serving; it does not issue tokens or invoke business services. Documentation is
disabled by default. `HEATSHIELD_API_DOCS=1` makes a read-only reference available
in Flask debug/testing mode. The separate `HEATSHIELD_API_DOCS_INTERACTIVE=1`
flag also requires explicit DEBUG and a direct loopback client with a strict
local Host. TESTING alone cannot enable request execution. Production with DEBUG
disabled refuses accidental interactive opt-ins. Forwarding headers are not
accepted as proof of a local origin; public proxies/tunnels and non-loopback
server binds are outside the supported deployment boundary.

The template conditionally exposes Authorize/Try it out. Interactive mode uses
locally vendored, integrity-checked Swagger UI 5.34.1 assets and a fixed request
policy derived from the checked-in OpenAPI operations. Only same-origin approved
paths/methods may execute. Public health and contract fetches carry no bearer
header; Swagger fetch executions omit cookie credentials and reject redirects.
Ordinary browser navigation and asset loading retain browser-managed cookie
behaviour. Query configuration, external schema validation and token persistence
are disabled. The original
read-only mode keeps its request-execution and token-entry restrictions. Both
modes retain CSP nonce protection, framing restrictions, no-store, nosniff,
referrer protection and a static JSON fallback.

Local token acquisition reuses Django password authentication and
`issue_api_token()` for an existing active staff account. Actual group membership
controls claims; no identity/permission override, automatic administrator grant or
new token endpoint is introduced. Swagger holds that five-minute credential only
in memory. API authentication, validation, response mappings, audit transactions,
AI approval and booking eligibility remain unchanged. This boundary assumes a
trusted local workstation and browser profile. Application CSP cannot control
privileged browser extensions or inspection tools, and in-memory storage cannot
protect tokens from privileged local software or a compromised browser.
The [API guide](api.md#api-documentation-and-validation)
provides isolated-database demonstration commands and evidence precautions.

## Centre lifecycle and historical access

`centres:write` is independent of request and booking claims and comes only from
explicit `HeatShield Centre Managers` membership. The Django workspace also
requires explicit booking-read membership. Closing a centre retains its existing
`bookings:write` requirement. Staff identity always comes from the verified JWT.
Django uses its existing authenticated HTTP clients, forms and CSRF protections;
it never accesses Flask's database directly.

Centre mutations acquire the same `BEGIN IMMEDIATE` write transaction as booking
creation, cancellation and reassignment. Capacity updates count all active
bookings, including reassignment flags, and exclude cancellations. Reopening
checks capacity and clears `needs_reassignment` on each flagged active booking
still assigned to the centre. Each affected booking gets a new `updated_at`.
The centre state, booking updates and staff-attributed audit events commit
together. The same explicit operation on an already-open centre can clear
legacy flags. Only a closed-to-open transition emits `centre.reopened`, and
only a cleared flag emits `booking.reassignment_cleared`. Retrying after
all flags have cleared preserves booking versions and audit history.
PATCH preserves omitted values and
uses last-write-wins for the same supplied metadata field. No optimistic version
system or automatic retry of uncertain writes is introduced.

Archival requires a closed centre without active bookings. A nullable canonical
UTC millisecond `deleted_at` remains private; `is_archived` is the public derived
flag. A named database check requires archived centres to remain closed and
rejects invalid stored timestamps. Archived centres are immutable through normal
management, except idempotent repeated DELETE. Their booking destinations are
refused with the existing `centre_closed` contract and availability is zero.
Ordinary lists exclude them; `archived=true` and historical detail reads retain
authorised access. The historical summary counts bookings independently of centre
visibility. The occupancy report includes only current centres, open or closed.
Seeding neither restores nor duplicates an archived seed record.

The four centre audit actions share their business transaction. Approved capacity,
opening-hours, operational-state and deletion values may be stored. Edits to
name, area, address, postcode, coordinates or provenance record only their field names. A metadata-only update explicitly supports
`before=None` with an after-state of `changed_fields`, preserving meaningful
history without copying arbitrary text. The support-request audit allowlist is
unchanged. Rejections and no-ops never record a success event. Existing immutable
history triggers and recursive-trigger protections remain in force.

## Reliability and private diagnostics

`failure_handling.py` handles Flask's final `InternalServerError` boundary after
the service transaction has unwound. Genuine SQLAlchemy `OperationalError`
instances wrapping SQLite `OperationalError` use the numeric DBAPI result code:
primary `SQLITE_BUSY`, including its extended codes, returns JSON 503
`database_unavailable`. Integrity violations, `SQLITE_LOCKED`, invalid SQL,
read-only failures and programming errors retain JSON 500 `internal_error`.
Messages are fixed and contain no exception-derived details. There are no
automatic retries or changes to transaction/session ownership. Flask decides
whether to propagate an exception in testing before this handler runs.

`observability.py` provides the small `SafeFlask` integration. It replaces Flask's
pre-handler exception logging and sanitises the app-owned fallback exception
logging path before handlers receive records. Safe categories and numeric SQLite
codes come from the actual exception; original exception objects, messages, SQL
parameters and traceback information are not attached to diagnostics. This
preserves useful error logging without fabricating replacement exceptions.

Every HTTP request receives a fresh server-generated UUID4 in request-local
state and the `X-Request-ID` response header. Caller-supplied identifiers are
ignored. Completion is recorded after Flask response processing, including
unmatched routes and handled failures. One `request.completed` record carries
`request_id`, allowlisted `method`, registered `route` template (or `<unmatched>`),
`status_code` and finite non-negative `duration_ms` measured with a monotonic
clock. Failure records additionally carry a fixed `failure_category` and, where
available, validated `sqlite_errorcode`. Informational diagnostics are enabled
on the application logger under normal configuration; 5xx completions and
`request.failed` diagnostics use ERROR. Standard log messages also render the
approved metadata so the correlation ID is useful without a custom collector.

Diagnostics are not business audit events. They never include resident/AI/staff
text, credentials, raw bodies, request paths or query strings. In addition to
audit URL redaction in the bundled servers, operators must review collection,
access, retention and redaction for deployment loggers and keep production debug
tracebacks disabled. Request processing outside the Flask error-handling
boundary is not made safe by an API JSON handler alone.

SQLite's five-second busy timeout is unchanged. Django also uses a five-second
HTTP timeout, so receipt of a 503 cannot be guaranteed at that boundary without
an agreed end-to-end timeout budget. A client timeout is not proof that a write
failed. Diagnostics describe response preparation, not delivery to the client
or consumption of streamed responses.

Real independent-connection tests cover both blocked `BEGIN IMMEDIATE` and late
commit contention across request updates, bookings, closure, duplicate review
and AI approval. Complete six-entity snapshots, audit history and availability
remain unchanged, and subsequent requests and reused sessions recover. These
checks do not establish behaviour for disk corruption, disk-full conditions,
WAL contention or deployment/network failures.

## Collection scalability

Collection reads are currently unbounded. A retained fictional-data experiment
used the existing booking dataset generator with 1,000 and 5,000 support
requests, SQLite 3.45.3, two warm-ups and seven measured in-process HTTP reads.
Medians include database retrieval and JSON generation, not network latency.
Every response was 200 and six-entity hashes, integrity and foreign-key checks
were unchanged.

| Unfiltered collection | Small: rows / bytes / median ms | Large: rows / bytes / median ms |
| --- | --- | --- |
| Requests | 896 / 417,083 / 19.719 | 4,488 / 2,097,064 / 74.752 |
| Bookings | 2,310 / 394,441 / 23.310 | 11,495 / 1,978,931 / 121.870 |
| AI suggestions | 448 / 216,613 / 22.454 | 2,249 / 1,090,829 / 145.277 |

These measurements concern collection reads. Request-filtered booking and AI
reads remain small. The summary export has fixed buckets. Django still fetches
the complete filtered request list before paginating it. Location choices,
booking checks and pending-AI selection also use complete inputs. Duplicate
matching compares eligible rows in Python, so limiting its response alone
would leave the same comparison work.

Pagination remains deferred pending an agreed workload and frontend contract.
A future opt-in `limit` of 1–100 with an opaque cursor and `Link` continuation
could retain default responses, existing count semantics, filters and stable ID
ordering. Fetching at most `limit + 1` would bound each response; pages would not
form one transactional snapshot. Verification must cover legacy responses,
page bounds, filters, empty/final pages, duplicate parameters, soft deletion and
concurrent changes. These are design options, not implemented API features.

### Staff dashboard reports

The US15 download is an on-demand read, independent of the US12 panels.
The browser follows a same-origin dashboard link to Django. Django checks
the active staff account and both read grants, issues a five-minute JWT scoped
to request and booking reads, and calls the configured Flask summary endpoint.
Flask owns the database snapshot, statistics and serialisation. Django bounds
the response before validating the returned format, fixed aggregate fields or
CSV rows, numeric range and consistency. Only validated bytes become an
attachment with a server-defined filename and private response headers.
Malformed data and upstream failures produce a local error response. The
browser never receives the JWT, upstream error text or individual records.

On a staff home-page request with request-read access, Django reads demand
through its authenticated Flask client. It fetches occupancy only when the
staff member also has booking-read access.
Each call uses a token narrowed to its one read grant. Django validates the
response fields, numeric types, reconciled counts and nullable values before
rendering the panel. Only the aggregate figures and display labels cross this boundary.

Each `ReportService` method owns a SQLite read transaction. The first SELECT
establishes its snapshot. Demand uses that same snapshot for all three SELECTs
and one UTC reference time for all request ages. The separate occupancy GET
has its own snapshot and timestamp. A booking or request change can commit
between the two GETs.

Demand groups visible requests by status and category, groups by town/city and
area, and streams only the outstanding creation timestamps in batches of 512.
The number of queries is fixed. Age processing takes time proportional to the
outstanding population. Locality aggregation and the response grow with the
number of distinct localities. Occupancy uses one grouped outer join over
current centres and their active bookings, including centres with zero bookings.
The centre service supplies that query and availability calculation using the
caller's session. The report selects only the centre fields needed for occupancy.

`backend/report_metrics.py` contains framework-independent place normalisation,
availability and percentage helpers. Flask uses these rules in reports and
centre reads. Django reuses them to validate responses and display occupancy
on centre cards. The management screen keeps its existing centre and booking
reads. For editors who can choose a request, its booking form also reads the
active booking request IDs for eligibility. The dashboard client uses the
standard HTTP timeout and validates the
full JSON response in memory. The transport supports an optional byte limit
for callers such as the simulator. Dashboard reports have no fixed byte cap
and include every locality and current centre. Production-scale latency and
memory use remain unmeasured.

## Booking consistency

A booking reserves **one place for one simulated heatwave session**. Booking creation requires a visible `cooling_space` request in `open` or `in_progress` status, an open centre with capacity, and no other active booking for the same request. An active booking must be cancelled before the request can be deleted, marked `resolved`/`cancelled` or changed to another category.

Writes use SQLAlchemy sessions and SQLite `BEGIN IMMEDIATE` before validation reads. This coordinates capacity checks, closure, reassignments, request changes and audit writes across independent connections. A partial unique index prevents more than one active booking per request. Business changes and audit records commit together; failure rolls back the operation. Reports and duplicate candidate lists use consistent read snapshots.

Public RequestService commands own their transactions. `apply_request_changes()`
instead participates in the caller's existing write transaction and never begins,
commits or rolls it back. Manual updates and AI approval share actual-change
detection, active-booking restrictions, version advancement and private-field-safe
audit construction. AI approval retains its own readiness, safety, request-status
and stale-version checks before calling this operation. Its request update,
suggestion decision and audit records still commit atomically; approval never
creates a booking. AI generation continues to release its read snapshot before
calling the adapter, then revalidates under the write lock.

Creation retains the existing no-request-creation-audit contract. Actual private
edits record field names rather than resident values. Expected application errors
carry public metadata independently of Flask responses; route rendering retains
endpoint-specific messages and optional fields, including AI conflict details.
Database/audit failures propagate through the transaction instead of becoming
client validation errors.

Update routes retain the initial existence check before body validation, followed
by a fresh locked read. No-op changes preserve timestamps and audits. Historical
naive timestamps mean UTC; changed versions advance at millisecond precision,
including under frozen or backwards clocks. Original creation timestamps and
untouched records are preserved. The shared `next_version(previous)` compares
the complete historical instant, including sub-millisecond precision, before
selecting the next representable UTC millisecond. This prevents the former
naive/aware comparison failure during cancellation, reassignment and closure.
Its guarantee is per record, not a global ordering. Malformed or unrepresentable
history raises and leaves rollback to the caller rather than repairing records.
`utc_now()` supplies ordinary event timestamps, which may repeat or move
backwards with the clock. CentreService imports the public version utility
directly instead of a private booking helper.

Closing a centre marks it unavailable and flags active bookings for manual reassignment. A move validates that the selected destination is different, open and has free capacity; the existing booking ID is retained. Cancelled bookings do not consume capacity.

Opening hours are informational. The stored minute pair does not determine
whether a centre is operationally open, and booking services do not compare it
with the current clock. Three non-unique indexes support active bookings by
centre, all booking history by request and the reassignment queue. They retain
the existing partial unique index and all booking rules. The
[benchmark record](booking-index-performance.md) documents actual bound SQL, measured
benefits, storage/write costs and planner limitations.

## Database schema and operational boundaries

Flask startup creates the schema from SQLAlchemy metadata for a database with no schema objects. For an existing business database it validates tables, indexes, constraints and immutable-history triggers against the declared model. An incompatible database fails startup without automatic repair or modification. Schema evolution therefore requires an explicit data-preservation plan.

Request records have an internal `deleted_at` marker; soft-deleted requests are excluded from ordinary request results and cannot be booked. Audit and duplicate-review records remain immutable. The demand report exposes town/city and area group labels. Occupancy identifies each current centre. Neither report includes resident identities, contact details, descriptions or coordinates.

History protection depends on supported writer connection configuration. Flask,
Alembic and legacy-maintenance connections set `recursive_triggers=ON` and verify
the setting before transactions begin, refusing access if it cannot be enabled.
The existing DELETE triggers then also reject implicit deletions made by
`INSERT OR REPLACE` and `REPLACE INTO`. The UPDATE/DELETE triggers and schema
remain unchanged. Seeding uses Flask connections; verified registration uses
Alembic connections. External connections that disable recursion, code that
changes it after setup, and administrators able to modify the schema are outside
this safeguard. Arbitrary direct-SQL audit inserts are not authenticated by the
triggers, and integrity/foreign-key checks cannot detect a valid replacement
that already changed historical meaning.

`configure_sqlite_writer()` rejects an already active transaction before issuing
SQL. It enables foreign keys and recursive triggers and requires recursive
readback `(1,)`; it does not begin, commit or roll back work. Flask retains its
isolation/events and `heatshield_casefold` SQL function, Alembic retains revision
transaction ownership, and legacy maintenance retains `synchronous=FULL`,
journal validation and locking. Read-only preflight and in-memory historical
reference schemas are not business-writing connections.

Named database checks protect centre capacity and request choices:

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

The opening-hours assessment at `hs_0004` follows the attributes and dependencies required by the current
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

The frozen revision chain is `hs_0001` (five-table baseline), `hs_0002` (AI
suggestions), `hs_0003` (capacity/status/priority constraints), `hs_0004`
(structured opening hours and booking indexes), `hs_0005` (US10c emergency flags) and `hs_0006`
(centre archival), `hs_0007` (centre location) and `hs_0008` (support request location). Released definitions are not rewritten when current models change. Each
upgrade validates its exact predecessor schema and historical records before
applying schema changes. Incompatible values are rejected rather than rounded,
truncated or repaired.

The Alembic environment owns one `BEGIN IMMEDIATE` transaction through the
revision update, keeping foreign keys enabled. The table rebuilds at `hs_0003`
and `hs_0004` use temporary snapshots to verify the six business entities then
present, including storage types, IDs, relationships, timestamps, indexes, triggers,
audit/review/AI history and autoincrement metadata. Parent/child rebuild order
preserves foreign keys. Historical hours must be NULL or complete canonical
ASCII bytes and reconstruct exactly after conversion; embedded NULs and malformed
UTF-8 are rejected. A failure rolls back schema, data and revision together.
The [persistence decision](decisions/sqlalchemy-orm.md#versioned-schema-changes)
describes each revision's validation and rebuilding procedure.

Registration recognises exact frozen unversioned `hs_0001` through `hs_0008`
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

`hs_0006` validates the full frozen `hs_0005` schema, including the emergency
flag table, its indexes and immutable-history triggers. It appends a checked
nullable `deleted_at` column to cooling centres in the same transaction as the
revision update. Existing centres have a NULL archival timestamp. All seven
business tables keep their records and relationships without a table rebuild.

`hs_0007` adds optional address, postcode, WGS84 latitude and longitude, and
coordinate provenance. The migration extends the frozen archival schema inside
the existing SQLite write transaction. It requires no provider or API key.

## Geographical service boundary

For a cooling centre, Django obtains a proposal through the authenticated Flask lookup endpoint. Only
Flask sends the validated postcode to the fixed HTTPS Postcodes.io endpoint.
The client verifies TLS, follows no redirects, sends no staff credentials and
accepts at most 16 KiB of response data. A lookup has an overall three-second
budget within the five-second Django client timeout. Up to four provider workers
can run per Flask process. An OS name lookup can outlive the caller's deadline
and retains its slot until it returns. While all slots are busy, the API returns
503 immediately. The service never retries a lookup automatically.
The lookup runs outside database write transactions. A staff-bound signed receipt
binds the accepted centroid to the requested postcode. CentreService checks the
current address and postcode under the write lock when staff replace coordinates.
For explicit removal, Django forwards the five geographical values from the
staff member's signed removal snapshot. Flask acquires its SQLite write lock,
reads the centre and checks the address, postcode, coordinate pair and source
before changing any field. A competing replacement therefore survives a stale removal.
The audit entry and centre update commit together. Geographical audit data is
limited to the names of changed fields.

The stored pair and source allow a future consumer to distinguish missing
coordinates, a postcode centroid and a manual location without an external call.
Availability remains based on operational state and active bookings.

### Current support location

RequestService reuses the centre postcode grammar and bounded Postcodes.io
client. Flask automatically looks up a supplied postcode on creation and a new
or resubmitted unresolved postcode on edit. An existing pair for the same
canonical postcode is reused. Only the canonical postcode leaves Flask for
lookup. Historical requests start with all three new fields NULL after `hs_0008`. The database enforces a canonical postcode
and a complete, in-range numeric pair associated with that postcode. A saved
position is an approximate postcode centroid and requires no map credentials.

The service finishes its read transaction before calling the provider. Inside
a new SQLite write transaction it reloads the request, checks the whole-request
version and editable status, and saves the staff-entered town/city and area,
postcode, coordinates, version and field-name-only audit event together.
Postcodes.io supplies the position. Administrative names from the provider do
not replace the town/city or area. Creation keeps its existing audit policy.
A change away from a postcode and back invalidates a lookup started on the
original version. A genuine location change also invalidates pending AI approval
and current duplicate-review versions. It preserves the description revision,
emergency history, bookings and availability.

Django fetches the postcode and a position status only when staff open the
location panel. Flask keeps numerical coordinates out of public representations.
`coordinates_for_requests(session, request_ids)` gives local Flask callers a
mapping from undeleted request IDs to coordinate pairs or `None`. It omits missing
and deleted IDs and performs no lookup. Future distance calculations can use
this read path without sending resident positions to a map or AI service.

Google Maps receives centre data only. AI inputs retain the existing town/city
and area fields. Resident postcodes and numerical positions are excluded from AI
inputs, and raw location values are excluded from business audits and application
diagnostics. Free text
remains a separate privacy boundary. Staff should keep addresses and postcodes
out of descriptions and notes. Existing email and phone redaction cannot
reliably remove location information typed into prose.

## Closure impact and resource allocation

The Django centre workspace sends one scoped read to Flask. `ClosureImpactService` owns one explicit SQLite read transaction, projecting scalar booking, request and centre facts through the existing ORM. The request eligibility classifier is also used by the live booking service. Each active booking occupies one seat at its assigned centre, including after its flag is cleared. A bounded left join preserves affected rows whose requests are unavailable. A grouped active-booking join derives alternative capacity. The service copies immutable inputs and releases the transaction before calculating resident-to-destination distances or running either algorithm.

`backend/allocation.py` depends only on the standard library and shared coordinate validation. It has no app initialisation side effects. A validated problem contains stable IDs, operational priorities, available places and feasible pairs. Both solvers consume that identical input. The service checks assignments, priority counts, capacity and cardinality independently before converting them to allowlisted public results. Only the chosen outcomes survive publication. A single row can have different recommended destinations across the two plans.

### Objective and solver

For N eligible bookings use B = N + 1 and D = 20,100,000 metres. Locally calculate the Haversine angle, clamping its intermediate value to [0, 1], and multiply by 6,371,000 metres. The rounded spherical antipode distance is below D. Round a non-negative distance to the nearest integer metre, half up, before optimisation. Every eligible pair remains feasible when either coordinate pair is missing.

The source-to-booking edges have capacity one and cost `(B² − reward) × M`. Rewards for urgent, high, medium and low are B², B, 1 and 0. On each unit booking-to-centre edge the cost is the known integer distance or U for an unknown distance. Centre-to-sink edges have zero cost and capacity equal to the available places. Set U = ND + 1 and M = NU + 1. The base-B reward ranks the three higher-priority counts exactly. At fixed flow the aggregate source constant is fixed. M exceeds any total geographical cost, and U exceeds any possible swing in total known metres. Increasing flow always takes precedence over all costs. Low allocations are determined by flow and the higher-priority counts.

Successive Shortest Augmenting Path starts with zero potentials on non-negative usable edges. Dijkstra uses `cost + potential[u] − potential[v]`. After settling the sink at T, increment each potential by its distance capped at T, using T for unreachable vertices. This preserves non-negative reduced residual costs and gives the reverse of every chosen path edge zero reduced cost. Reverse edges permit reassignment of a previous unit of flow. Absence of a negative residual cycle establishes minimum cost at each attained flow. An unreachable sink establishes maximum flow. Stable construction, a heap ordered by distance and vertex index, and retaining the first predecessor on equal cost resolve equivalent solutions reproducibly.

For N bookings, C centres and K feasible pairs there are V = N + C + 2 vertices and E = N + C + K forward edges. Residual storage holds 2E edges, independently of the number of free places. Space is O(V + E) and time is O((F + 1) E log V) for F allocations. Empty problems bypass graph construction. Greedy processes priorities in descending order, ties by booking ID, then selects the nearest known remaining destination, breaking ties by centre ID and falling back to an unknown distance. Both reach min(N, total available places) under today's complete eligibility graph. The global plan can improve location assessability or total distance.

Within an equal priority group, incomplete positions or long distances can reduce the chance of receiving a scarce place. Stable identifiers can also affect exact ties. These are operational coordination choices. Queue age, medical suitability and opening hours are outside the objective.

### Reliability, authorisation and privacy

Each process admits one simulation at a time, using a non-blocking slot which is released on every exit. One bounded read obtains up to 129 affected rows and another up to 33 eligible destinations to detect overflow. For N eligible bookings, C eligible centres and F possible allocations the service rejects K = NC > 2,048 or `2(F+1)(N+C+K) > 400,000` before constructing the pairs. A monotonic three-second work budget complements these structural limits. The simulation temporarily sets a 250 ms SQLite busy timeout and installs a progress callback on its own fresh connection. Cleanup restores the prior busy timeout and clears the callback. A selective read can still be expensive when few centres qualify. Bounds, SQL query plans and elapsed-time checks address different parts of that cost.

The route checks actual response bytes and elapsed time after JSON encoding. Django retains the five-second transport default and bounds success and error reads. Transport timing and process-local admission do not provide a deployment-wide CPU or concurrency guarantee. Resource rejections produce no partial plan. [Measured evaluation](closure-impact-evaluation.md)

Flask verifies both read grants in one JWT decode. Django signs a read-only intersection token for active staff who hold both grants. Location lookup is never called during simulation. Private integer costs and resident coordinates remain inside Flask. Rounded assigned distances still convey approximate geography and receive protected, non-cacheable handling.

The geographical allocation layer is first-party SVG. Its optional Google basemap uses a separate document at the fixed URL `/maps/allocation-basemap/`. An HTTP sandbox and the iframe's `sandbox="allow-scripts"` give that document an opaque origin. The iframe request omits the referrer. Its initial camera uses a coarsened extent of the ordinary current centre directory, independently of the closure simulation. This also keeps the source-centre URL out of the provider document's base URL.

The basemap reports its viewport to the staff page through a one-way message. Google's documented inverse projection supplies two samples at fixed screen pixels on a north-up, untilted map. Their longitude difference gives the displayed world width in CSS pixels, including at intermediate zoom levels. The parent validates the sending window, opaque origin and numeric measurement before projecting its own points and flows. User pan and zoom expose the requested basemap area to Google. Booking identifiers, resident positions and distances, selected centre lists and volume labels stay outside the provider frame. A failed provider load leaves the server-rendered schematic and centre key available. [Google Maps coordinate system](https://developers.google.com/maps/documentation/javascript/coordinates) · [MapCanvasProjection](https://developers.google.com/maps/documentation/javascript/reference/overlay-view#MapCanvasProjection)

Manual moves retain the existing write transaction. Bookings must still be active and flagged, requests eligible, and destinations different, open, unarchived and available. If reopening commits first, it clears the source booking's flag and a pending move is refused. If a move commits first, reopening the old centre leaves the moved booking alone. A later closure can flag the booking again. The current write contract checks operational validity at submission and does not compare an expected booking version, source episode, priority or geographic snapshot. A previously optimal suggestion may therefore be outdated even when a newly chosen manual move is valid.

## Integrity verification

The tests exercise direct SQLite inserts and updates independently of API input
validation, plus populated migrations, historical registration, schema equality
and rollback after injected failures. The [README verification record](../README.md#tests-and-verification)
records the before/after TDD evidence and independent targeted results.

The root `pytest.ini` sets `testpaths = tests` for default pytest discovery.
It does not configure database isolation or run the Django suite; existing
fixtures provide temporary databases and Django retains its separate test runner.

## Automated quality assurance

The existing GitHub Actions workflow runs each regression suite once, under
branch coverage. Backend tests use `-W error`; Django retains its own test runner
and system check. Ruff, incremental formatting, Bandit and dependency auditing
are independent checks within the same job. Pull-request, main-push and manual
triggers, read-only permissions and disabled checkout credential persistence
remain. Actions are pinned to reviewed commit SHAs. The 15-minute job timeout
remains; local timings do not establish hosted-runner execution time.

`requirements-bootstrap.txt` pins pip 26.2, which contains the reviewed installer
security fixes. The only existing application direct dependency upgrade is
python-dotenv 1.2.1 to 1.2.2. Its patched `.env` rewriting APIs are not used by
HeatShield, but retaining the affected package version is unnecessary. See the
[dotenv advisory](https://github.com/advisories/GHSA-mf9w-mj56-hr94) and
[pip release notes](https://pip.pypa.io/en/stable/news/).
`requirements-dev.txt` pins Ruff 0.17.6, Bandit 1.9.4, pip-audit 2.10.1 and
coverage 7.17.5. Shared transitive constraints retain existing application
versions; stevedore 5.5.0 avoids a Bandit API deprecation without suppressing
warnings. Dependency metadata retains platform-specific selection. These pins
improve reproducibility but are not a hash-verified lock of downloaded artefacts.

Dependency auditing covers the installed application, development and installer
packages, with strict failure on incomplete collection and no vulnerability
ignores. This avoids relying solely on a requirements resolver that can omit
already satisfied bootstrap dependencies. Advisory-service or package-index
failure is a failed/incomplete audit, never evidence of zero vulnerabilities.

Ruff selects only `E4`, `E7`, `E9` and `F`, targeting Python 3.12. Fixture imports
use explicit re-export aliases to retain pytest discovery. The six inline
`E402` exceptions identify required Django/path bootstrap ordering. Formatting
uses an exact deferred-file list rather than directory exclusions: initially
128 legacy files and four released revisions are deferred/frozen. New modules
and future migrations enter formatting checks automatically. Adopting a file
requires formatting it and removing its deferred entry; no global reformat or
change to released migration definitions is required.

Bandit scans all application, maintenance and migration modules, excluding test
code. No rule is disabled and `nosec` annotations cannot bypass the checker.
`quality/bandit-baseline.json` records each reviewed finding with its
path, line, rule, severity/confidence, code hash and reason. Whole-file hashes
also protect the surrounding safeguards, normalising only checkout newlines.
New, moved, duplicated or stale findings, changed sources, tool-version drift
and incomplete scans fail verification.

| Reviewed findings | Safeguard and boundary |
| --- | --- |
| Medium `B608` findings in the legacy migration utility and frozen `hs_0003` through `hs_0005` | Fixed table lists and exact historical-schema validation under the write transaction constrain interpolated identifiers. Business values are copied or bound, not interpolated. Released definitions remain unchanged. |
| Low `B105` in `scripts/us09_evaluation_probe.py` | Explicitly fictional signing key in a temporary `TESTING` application. It is not a deployment credential. |
| Low `B404` and `B603` in that probe | Fixed Git command and allowlisted revision, with no shell. |
| Low `B607` in that probe | Developer-only Git lookup assumes a trusted local PATH; it is not reachable through an API request. |
| Low `B404` and `B603` in `scripts/check_format.py` | Fixed arguments invoke Ruff through the current Python executable, without a shell or PATH-selected executable. Report and baseline paths are validated. |

The coverage configurations measure production Python separately for backend
and frontend, excluding test code. Backend reports also show migration and
maintenance coverage separately; neither changes the application threshold.
Django entrypoints remain in its scope. Some Django entrypoint/token cases also
run in backend security tests, so separate-suite percentages do not credit every
cross-suite execution. The standalone evaluation probe is reported separately
and does not reduce the backend application denominator.

| Application | Measured Windows baseline: lines / branches | Provisional floors: lines / branches |
| --- | --- | --- |
| Flask/backend | 98.78% / 96.76% | 98% / 96% |
| Django/frontend | 91.37% / 83.82% | 91% / 83% |

`scripts/check_coverage.py` validates that every application module appears in a
branch-enabled report and compares aggregated counts independently. Rounded or
combined coverage percentages cannot satisfy either threshold. Below-floor
results are visibly reported but are not mandatory CI gates yet; invalid or
incomplete data always fails. After reviewing equivalent Linux measurements,
add `--enforce` to both workflow invocations to enable the provisional floors as
mandatory gates. Linux dependency markers and wheel availability are verified,
but they do not establish Linux test execution or hosted Actions success.
Coverage is evidence of execution, not proof of software correctness.

The workflow uses fresh temporary databases and fictional settings with dotenv
loading disabled. Failure artefacts contain only explicit coverage summaries,
sanitised security findings and dependency audit data, retained for seven days.
Databases, backups, `.env`, raw test output and caches are excluded. The existing
business audit trail and application logging are unaffected. Local commands are
in the [README](../README.md#automated-quality-checks).

## Current implementation scope

The Flask API supports health, requests, centres, bookings, duplicate reviews, reporting, emergency flags and staff-reviewed AI suggestions. The integrity, structured-hours and booking-index changes preserve API contracts and Django workflows. Approving an AI suggestion still does not create a booking; staff use the separate booking API and its current availability checks.

The merged copied-text refusal work from
[PR #37](https://github.com/MateuszPro/heatshield-com6402/pull/37) remains in force.
The Emergency Flags API from [PR #38](https://github.com/MateuszPro/heatshield-com6402/pull/38)
tracks description revisions separately from `updated_at`. The request service
checks emergency wording on creation, description changes and reopening. An open
flag blocks request closure, deletion and AI approval, including approvals that
would leave the request values unchanged. Flag checks use the existing write
transaction. Closing a flag records the staff decision and its audit event
atomically and preserves the request version. Private notes are excluded from
ordinary request responses, audit snapshots and AI input.

Emergency history and staff decisions are available through the protected Flask
endpoints. The dedicated Django emergency interface is tracked separately in
[PR #41](https://github.com/MateuszPro/heatshield-com6402/pull/41).

The SQLite design is appropriate for the assessed local prototype. It is not a claim of high-throughput production scalability. Swagger remains read-only unless the separate interactive opt-in, explicit DEBUG and direct loopback access requirements are satisfied; interactive calls use the existing protected API.
