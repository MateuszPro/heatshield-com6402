# HeatShield — booking index test preparation

## Status and scope

Phase 3 test preparation evaluates three proposed booking indexes together. The
production ORM metadata and released migrations remain unchanged. The indexes
are installed only in isolated test and benchmark databases after normal Flask
schema initialisation. This does not demonstrate that an existing application
database can yet be upgraded or restarted with these indexes.

The recorded run on 27 November 2026 produced **3 expected failures and 15 passing
tests in 3.60 seconds** across the three new test files. The failures identify the
three absent indexes in the current ORM-created schema; they are unimplemented
schema requirements, not failures of booking validation. An earlier attempt
encountered 18 Windows temporary-directory permission errors during setup. Those
errors did not exercise the assertions. A new dedicated `--basetemp` directory
allowed the recorded run to complete.

This is targeted verification, not a complete backend or Django regression run.
An additional targeted run of the existing booking, booking-management,
booking-integrity, booking-audit, request-booking-consistency, opening-hours
integrity and opening-hours ORM files passed **188 tests in 11.91 seconds**.
This result is separate from the 18 new index-preparation cases. Git whitespace
checks also passed.

Phase 2 remains incomplete until migration sequencing is agreed and its pending
migration tests pass. No migration revision is allocated by this work.

## Proposed definitions and existing protection

```sql
CREATE INDEX idx_bookings_active_centre
ON bookings (centre_id) WHERE status = 'active';

CREATE INDEX idx_bookings_request
ON bookings (request_id);

CREATE INDEX idx_bookings_reassignment
ON bookings (id) WHERE needs_reassignment = 1;
```

`idx_bookings_active_centre` supports capacity calculations, centre availability
and closure selection. `idx_bookings_request` includes cancelled booking history
as well as active bookings. `idx_bookings_reassignment` contains the smaller
flagged queue in booking-ID order.

The existing unique partial index
`idx_bookings_one_active_per_request ON bookings (request_id) WHERE status = 'active'`
remains in place. The new full request index does not replace its uniqueness
guarantee. No additional index candidates are introduced in this preparation.

## Automated contracts and behaviour

| File | Verification |
| --- | --- |
| [Schema tests](../tests/test_booking_index_schema.py) | Eight cases inspect stored SQLite definitions: the three proposals and the existing unique index, each with current and candidate schemas. Assertions cover names, indexed columns, uniqueness, partial flags and predicates. Three current-schema cases remain RED. |
| [Behaviour tests](../tests/test_booking_index_behaviour.py) | Six cases run three real API scenarios with current indexes and with all three proposals. They check direct database and API uniqueness, ordered active/cancelled history, availability, full-centre rejection, cancellation, closure flags, idempotent closure, manual reassignment and audit history. |
| [Query tests](../tests/test_booking_index_queries.py) | Four cases combine active-heavy/history-heavy data with absent/present planner statistics. They compare captured query results, intended index use, ordering, additional sorting/automatic-index work, complete business records and SQLite integrity. |

The behaviour assertions inspect persisted records and audit events, including
unchanged state after rejected operations. Booking identity and creation history
survive reassignment. Cancelled bookings release capacity and leave the flagged
queue. No booking validation is mocked.

The query tests use 3,000 fictional requests per case. They assert structural
plan properties and relevant index names, rather than complete version-dependent
`EXPLAIN QUERY PLAN` strings. There are no absolute execution-time thresholds or
required speed-up ratios.

From the repository root, PowerShell can run these tests with a fresh temporary
directory:

```powershell
$indexTestDirectory = Join-Path ([System.IO.Path]::GetTempPath()) ("heatshield-index-tests-" + [guid]::NewGuid().ToString("N"))
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp $indexTestDirectory tests/test_booking_index_schema.py tests/test_booking_index_behaviour.py tests/test_booking_index_queries.py
```

Use a new directory: pytest manages the contents of its `--basetemp` location.
The current expected result has a non-zero exit status because the three schema
requirements have deliberately not been implemented.

## Reproducible benchmark method

The optional [benchmark runner](../tests/benchmark_booking_indexes.py) uses the
shared [fixture and capture helpers](../tests/booking_index_helpers.py). Run:

```powershell
& .\.venv\Scripts\python.exe -B tests/benchmark_booking_indexes.py
```

The runner always creates a new system temporary directory, accepts no database
path, and prints the location of `results.json`. Its databases and output remain
available for inspection. The command does not overwrite demonstration databases
or the evidence stored under `docs/`. Defaults are 5,000 and 50,000 requests with
two cancelled bookings per request, plus a 5,000-request profile without cancelled
history. `--request-counts`, `--rounds` and `--warmups` allow explicit alternative
experiments; the recorded evidence uses the defaults.

The procedure is:

1. Initialise a fresh database through Flask and populate all six business
   entities with deterministic fictional data. Random seeds are 314159 and 271828.
2. Copy that database into identical baseline and candidate files. Add exactly
   the three proposed indexes to the candidate; preserve every existing index.
3. On a separate capture database, execute authorised Flask API requests.
   SQLAlchemy's `before_cursor_execute` event records actual SQL and DBAPI
   parameters. Queries are not reconstructed by hand or rendered with literal
   values substituted for bindings.
4. Replay each captured SELECT on the baseline and candidate. Compare exact row
   order where SQL specifies `ORDER BY`; compare multisets otherwise. Execute
   `EXPLAIN QUERY PLAN` with the same SQL and parameter values.
5. Fully fetch results, perform three warm-ups, then collect nine executions per
   side while alternating baseline/candidate order. Record each sample and its
   median. Repeat after running `ANALYZE` on both copies, keeping the statistics
   regimes separate.
6. Measure insert, cancellation and reassignment maintenance batches after
   `ANALYZE`. Each batch starts `BEGIN IMMEDIATE` and rolls back. Verify all
   business records, `integrity_check` and `foreign_key_check` afterwards.

There are 27 captured SELECTs per profile, including booking histories,
availability, reassignment, report queries, request filtering, duplicate and AI
history, active-booking lookup, capacity validation and closure selection.
Creation and closure change only the capture file. All captured SELECTs are
replayed against the copies made **before** those mutations; these timings
measure data access, not the complete creation or closure lifecycle. The separate
API behaviour tests verify those operations.

For example, the capacity SELECT captured during booking creation is:

```sql
SELECT count(bookings.id) AS count_1
FROM bookings
WHERE bookings.centre_id = ? AND bookings.status = ?
```

Its parameters are `[42, "active"]` for an ordinary centre and `[1, "active"]`
for the hot centre. Centre-list availability binds `["active"]`; request history
binds `[101]`. SQLAlchemy renders the reassignment Boolean comparison as
`bookings.needs_reassignment = 1`, with no parameters. These actual forms, rather
than assumed equivalents, are used to check partial-index applicability.

## Recorded datasets and environment

The run used Python 3.12.6, SQLAlchemy 2.0.58 and SQLite 3.45.3 on Windows 11.
SQLite settings were DELETE journalling, `synchronous=2`, `cache_size=-2000`,
4,096-byte pages, automatic indexes enabled and foreign keys enabled. All
profiles have 100 centres, including ten closed centres. About 20% of bookings
are directed to centre 1. Request categories/statuses are varied, approximately
10% of requests are soft-deleted, and active bookings are assigned only to
eligible requests. Closed-centre active bookings and a small additional sample
are flagged for reassignment.

| Profile | Requests | Bookings | Active | Cancelled | Flagged active | Audit records | Duplicate reviews | AI suggestions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Small history-heavy | 5,000 | 11,495 | 1,495 | 10,000 | 142 | 20,000 | 2,500 | 2,500 |
| Large history-heavy | 50,000 | 114,964 | 14,964 | 100,000 | 1,488 | 200,000 | 25,000 | 25,000 |
| Small active-heavy | 5,000 | 1,483 | 1,483 | 0 | 150 | 20,000 | 2,500 | 2,500 |

These are controlled distributions, not production telemetry. The AI rows are
identified as `test_fixture`; no LLM calls or real resident data are involved.

## Query plans and measured reads

The following plan changes describe the large history-heavy profile without
statistics. The linked evidence retains every full plan in both regimes.

| Query | Baseline plan | Three-index candidate plan |
| --- | --- | --- |
| Request booking history | `SCAN bookings` | `SEARCH bookings USING INDEX idx_bookings_request (request_id=?)` |
| Capacity count | Scan `idx_bookings_one_active_per_request` | Covering search of `idx_bookings_active_centre (centre_id=?)` |
| Centre availability list | Centre scan; automatic partial covering booking index and Bloom filter | Centre scan; covering search of `idx_bookings_active_centre` |
| Closure booking selection | `SCAN bookings` | Search `idx_bookings_active_centre (centre_id=?)` |
| Reassignment queue | `SCAN bookings` | `SCAN bookings USING INDEX idx_bookings_reassignment` |
| Active-booking uniqueness lookup | Covering search of the existing unique partial index | Same existing unique index |

Scanning the small flagged index is appropriate; a `SCAN` label alone does not
establish a performance defect. After `ANALYZE`, the large baseline availability
query instead scanned the active-request index within its join, while the
candidate retained the covering centre search. This explains the different
baseline timings between statistics regimes.

All times below are baseline-to-candidate medians in milliseconds for the large
history-heavy profile. These are separate paired comparisons within each regime.

| Query | Without statistics | With statistics |
| --- | ---: | ---: |
| Request history, three rows | 6.3953 → 0.1199 | 6.2847 → 0.0897 |
| Ordinary-centre capacity | 0.5463 → 0.0546 | 0.5594 → 0.0612 |
| Hot-centre capacity | 0.5963 → 0.1660 | 0.5886 → 0.1678 |
| Centre list, 100 rows | 15.5956 → 1.2174 | 83.7335 → 1.6913 |
| Centre detail | 0.6488 → 0.0757 | 0.7420 → 0.0819 |
| Closure selection, 122 rows | 7.0025 → 0.3073 | 0.7317 → 0.2236 |
| Reassignment queue, 1,488 rows | 10.6912 → 2.3038 | 8.5487 → 1.8667 |
| Complete ordinary-centre history, 903 rows | 8.2209 → 8.1377 | 8.1446 → 8.1494 |
| Booking report totals | 15.4983 → 15.4040 | 17.1777 → 16.9884 |
| Unfiltered bookings, 114,964 rows | 138.9097 → 146.1300 | 136.7063 → 142.7490 |

The smaller profiles also benefited on the intended paths without statistics:

| Profile | Request history | Centre list | Reassignment queue |
| --- | ---: | ---: | ---: |
| Small history-heavy | 0.3984 → 0.0733 | 1.1404 → 0.3117 | 0.6769 → 0.2842 |
| Small active-heavy | 0.0631 → 0.0372 | 0.8591 → 0.3123 | 0.2843 → 0.2343 |

Complete centre history and unfiltered booking retrieval still scan the table.
The large unfiltered read was approximately 5.2% slower without statistics and
4.4% slower with statistics despite identical plans. This is an observed timing
regression to retain for follow-up; this run does not isolate its cause. It is
not evidence that every measured query improved or that unchanged plans guarantee
unchanged latency. Request grouping, open-request filtering, duplicate history
and AI history retained their baseline plan shapes. Their complete measurements
are included in the evidence rather than used to claim a booking-index benefit.

## Storage and write maintenance

Storage figures count occupied SQLite pages using
`page_size * (page_count - freelist_count)` before `ANALYZE`. They describe
allocated storage, not a guarantee of physical file growth or shrinkage.

| Profile | Baseline allocated bytes | Additional bytes for all three indexes |
| --- | ---: | ---: |
| Small history-heavy | 6,307,840 | 147,456 (144 KiB) |
| Large history-heavy | 63,864,832 | 1,462,272 (1,428 KiB) |
| Small active-heavy | 5,562,368 | 45,056 (44 KiB) |

Write timings use the same three-index candidate and nine paired samples after
three warm-ups. Each measured operation includes transaction acquisition,
`executemany` and rollback. It excludes durable commit, API validation and audit
insertion. The batch sizes differ where fewer flagged rows are available.

| Profile | Operation | Rows | Baseline → candidate median (ms) |
| --- | --- | ---: | ---: |
| Small history-heavy | Insert active bookings | 200 | 1.2193 → 1.6299 |
| Small history-heavy | Cancel active bookings | 200 | 1.1705 → 1.3565 |
| Small history-heavy | Reassign flagged bookings | 142 | 1.3752 → 1.6206 |
| Large history-heavy | Insert active bookings | 200 | 1.5389 → 2.1657 |
| Large history-heavy | Cancel active bookings | 200 | 1.3256 → 2.7541 |
| Large history-heavy | Reassign flagged bookings | 200 | 1.8471 → 2.7549 |
| Small active-heavy | Insert active bookings | 200 | 1.5550 → 1.7617 |
| Small active-heavy | Cancel active bookings | 200 | 1.8653 → 2.2043 |
| Small active-heavy | Reassign flagged bookings | 150 | 2.1260 → 2.5750 |

The selective read gains therefore carry measurable storage and write costs.
All profiles retained identical business records after the rollback experiments,
returned equal query results including specified ordering, passed
`integrity_check`, and had zero foreign-key violations.

## Evidence and remaining dependencies

[The recorded JSON evidence](booking-index-benchmark-results.json) contains the
environment, source SHA-256 hashes, dataset distributions, index definitions,
captured SQL and parameters, all baseline/candidate plans, all timing samples,
medians, storage measurements and preservation checks. It records a new run of
exactly the three proposed indexes; results from the earlier four-index
assessment portfolio are not reused as evidence for this combination.

Read timings measure SQLite execution and full fetch only. They exclude ORM
object materialisation, JSON serialisation, authentication, HTTP and Django
rendering. Repeated warm execution does not establish cold-cache behaviour,
concurrent writer latency or production workload frequency. The structural
query-plan assertions and synthetic distributions should be reviewed when the
SQLite version or application queries change.

The experiment currently rejects a baseline that already contains any of the
three proposed indexes. This prevents a future no-op comparison from being
reported as an improvement. Before GREEN metadata changes, prepare a preserved
pre-index schema fixture for comparative tests; otherwise the current comparison
helper will deliberately stop. Current-schema RED contracts should then pass
against the actual implementation.

Any eventual deployment requires coordinated ORM definitions, strict schema
validation and a versioned migration after the unresolved Phase 2 sequence.
Historical schema recognition also needs review before operational `ANALYZE`
is recommended, because it creates SQLite statistics objects. The temporary
experiments do not authorise changes to released migrations or demonstration
databases, and do not establish that any existing database has been migrated.
