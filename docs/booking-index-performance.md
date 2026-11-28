# Booking indexes and reproducible performance measurements

## Implementation and automated verification

Three indexes are declared on `Booking` in
[SQLAlchemy metadata](../backend/heatshield_api/models.py):

| Index | Columns | Partial predicate |
| --- | --- | --- |
| `idx_bookings_active_centre` | `centre_id` | `status = 'active'` |
| `idx_bookings_request` | `request_id` | None; includes cancelled history |
| `idx_bookings_reassignment` | `id` | `needs_reassignment = 1` |

The existing unique partial index `idx_bookings_one_active_per_request` is
unchanged. Its one-active-booking-per-request guarantee remains independent of
the full request-history index. No booking, closure or reassignment service rules
were changed.

The recorded metadata verification on 27 November 2026 produced
**25 passing focused tests in 6.33
seconds**. These retain the original 18 schema, behaviour and query cases,
including the three original missing-index assertions, and add seven experiment safeguards.
A separate targeted run of booking, schema, centre and opening-hours regressions
passed **296 tests in 19.43 seconds**. These are targeted results, not a claim that
the complete backend, Django or then-outstanding migration suites passed.
Git whitespace checks also passed.

The [schema tests](../tests/test_booking_index_schema.py) inspect fresh and
normally reopened ORM databases without installing fixture DDL. The
[behaviour tests](../tests/test_booking_index_behaviour.py) retain the existing
uniqueness, ordered history, capacity, closure, reassignment and audit assertions
against those implemented schemas. The
[query tests](../tests/test_booking_index_queries.py) retain their result and
structural plan assertions. The new
[experiment safeguards](../tests/test_booking_index_experiment.py) reject
identical indexed copies, missing or incorrectly defined candidate indexes,
changes to an existing index, changed business records and altered sequences.
They also verify normal candidate startup and rejection of the older control
schema without modifying either database.

## Reproducible comparison

The [experiment helpers](../tests/booking_index_helpers.py) start with an
actual ORM candidate, rather than adding proposed DDL after initialisation:

1. Flask creates the candidate through normal schema initialisation. Fictional
   records populate all six business entities while the implemented indexes are
   present.
2. Flask reopens the populated candidate through the unchanged schema validator.
   Independent SQLite inspection checks the stored index definitions, column
   order, uniqueness and partial predicates.
3. SQLite backups create the baseline and a separate API capture copy. Only the
   three approved indexes are dropped from the baseline, within an explicit
   transaction. Existing indexes, constraints and triggers remain intact.
4. Before measurement, both files are independently inspected using complete
   schema DDL and PRAGMA metadata. The comparison must differ by exactly the
   three indexes. Every business row and SQLite storage type, foreign-key
   definition and `sqlite_sequence` value must match. Integrity and foreign-key
   checks must pass on both sides.
5. Real authorised API calls execute on the capture copy. SQLAlchemy records
   their SQL and bound parameters at the DBAPI boundary. The same SELECTs are
   replayed on the untouched comparison snapshots.

The capture uses 27 SELECTs per profile, including histories, availability,
reassignment, reports, request filtering, duplicate/AI history, uniqueness,
capacity and closure selection. Creation and closure mutate only the capture
copy; replaying their SELECTs does not measure the complete operation lifecycle.
For example, capacity validation produces:

```sql
SELECT count(bookings.id) AS count_1
FROM bookings
WHERE bookings.centre_id = ? AND bookings.status = ?
```

The ordinary/hot-centre bindings are `[42, "active"]` and `[1, "active"]`.
Availability binds `["active"]`, request history binds `[101]`, and SQLAlchemy
renders reassignment as `bookings.needs_reassignment = 1`, without parameters.
These actual forms establish whether the partial indexes apply.

The benchmark never opens the deliberately older baseline as a Flask database.
It is an experimental SQLite control, not a schema accepted through a bypass.
The guards prevent a comparison with no index difference from silently reporting
a result. The candidate is not repaired or supplemented with hand-written index
DDL.

The [runner](../tests/benchmark_booking_indexes.py) retains three warm-ups and
nine alternating paired executions per query, fully consumes results, and
compares specified ordering exactly. It measures databases without statistics
and after `ANALYZE` separately. Planner settings must match, and compile options
and QPSG state are recorded. Write batches include transaction acquisition,
execution and rollback; all business records and integrity checks are verified
again afterwards. There are no absolute timing thresholds or required speed-up
ratios in the automated tests.

Run from the repository root in PowerShell:

```powershell
$indexTestDirectory = Join-Path ([System.IO.Path]::GetTempPath()) ("heatshield-index-tests-" + [guid]::NewGuid().ToString("N"))
python -B -m pytest -q -W error -p no:cacheprovider --basetemp $indexTestDirectory tests/test_booking_index_schema.py tests/test_booking_index_behaviour.py tests/test_booking_index_queries.py tests/test_booking_index_experiment.py tests/test_booking_index_migration.py
python -B tests/benchmark_booking_indexes.py
```

Use a fresh `--basetemp` directory because pytest manages its contents. The
benchmark always creates new temporary databases, accepts no database path, and
prints the JSON evidence location and the live terminal report. It does not save
a static report or overwrite any recorded evidence under `docs/`.

## Original exploratory measurements

The earlier [recorded experiment](booking-index-benchmark-results.json) added
exactly the three proposed indexes after populating an older schema. It remains
historical evidence; the current runner uses the actual implemented ORM indexes
and removes them only from its baseline copy.

Test-first verification before the metadata change recorded **three expected
failures and 15 passing tests in 3.60 seconds**. The failures identified absent
index definitions, not broken booking validation. A separate existing-regression
run passed **188 tests in 11.91 seconds**. Temporary-directory setup errors in an
earlier attempt did not exercise assertions and are not counted as test failures.

Both benchmark runs used three warm-ups, nine measured executions, Python 3.12.6,
SQLAlchemy 2.0.58 and SQLite 3.45.3 on Windows 11. SQLite settings were DELETE
journalling, `synchronous=2`, `cache_size=-2000`, 4,096-byte pages, automatic
indexes and foreign keys enabled. The deterministic seeds were 314159 and 271828.
The same fictional dataset distributions were used:

| Profile | Requests | Bookings | Active | Cancelled | Flagged active | Audit records | Duplicate reviews | AI suggestions |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Small history-heavy | 5,000 | 11,495 | 1,495 | 10,000 | 142 | 20,000 | 2,500 | 2,500 |
| Large history-heavy | 50,000 | 114,964 | 14,964 | 100,000 | 1,488 | 200,000 | 25,000 | 25,000 |
| Small active-heavy | 5,000 | 1,483 | 1,483 | 0 | 150 | 20,000 | 2,500 | 2,500 |


Requests have varied categories/statuses, approximately 10% are soft-deleted,
and active bookings belong to eligible requests. Ten of the 100 centres are
closed. Closed-centre active bookings and a small additional sample are flagged
for reassignment. These are synthetic distributions, not production telemetry.

The original large history-heavy medians, in milliseconds, were:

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


The original smaller-profile selective reads without statistics were:

| Profile | Request history | Centre list | Reassignment queue |
| --- | ---: | ---: | ---: |
| Small history-heavy | 0.3984 → 0.0733 | 1.1404 → 0.3117 | 0.6769 → 0.2842 |
| Small active-heavy | 0.0631 → 0.0372 | 0.8591 → 0.3123 | 0.2843 → 0.2343 |


Additional allocated storage in that run was 144 KiB, 1,428 KiB and 44 KiB for
the small history-heavy, large history-heavy and active-heavy profiles. For the
large profile, 200-row write batches measured 1.5389 to 2.1657 ms for inserts,
1.3256 to 2.7541 ms for cancellations and 1.8471 to 2.7549 ms for reassignments.
Full samples and all smaller-profile write results remain in the original JSON.

The original unfiltered read was approximately 5.2% slower without statistics
and 4.4% slower with statistics, despite identical plans. The run did not isolate
the cause. These observations are retained separately from the later measurements;
cross-run differences are not paired comparisons or evidence that every query
improved. Both files retain complete result-consistency and preservation checks.

## Implemented-index measurements

The implemented-index run used Python 3.12.6, SQLAlchemy 2.0.58 and SQLite 3.45.3 on Windows 11.
It captured 27 SELECTs per profile, using the same deterministic data-generation
seeds and distributions as preparation. Every profile has 100 centres, varied
request statuses/categories, soft-deleted requests and fictional audit, duplicate
review and `test_fixture` AI records. About 20% of bookings belong to one centre.

| Profile | Requests | Bookings | Cancelled bookings | Additional allocated storage |
| --- | ---: | ---: | ---: | ---: |
| Small history-heavy | 5,000 | 11,495 | 10,000 | 148 KiB |
| Large history-heavy | 50,000 | 114,964 | 100,000 | 1,540 KiB |
| Small active-heavy | 5,000 | 1,483 | 0 | 44 KiB |

The following are large-profile medians in milliseconds. Each arrow is a paired
baseline-to-implemented-candidate comparison; the ratio is baseline/candidate.

| Query | Without `ANALYZE` | Ratio | With `ANALYZE` | Ratio |
| --- | ---: | ---: | ---: | ---: |
| Request history | 7.2115 → 0.0951 | 75.83× | 7.3063 → 0.1130 | 64.66× |
| Ordinary-centre capacity | 0.6472 → 0.0642 | 10.08× | 0.6364 → 0.0686 | 9.28× |
| Hot-centre capacity | 0.6823 → 0.1893 | 3.60× | 0.6460 → 0.1803 | 3.58× |
| Centre availability list | 18.1418 → 1.4105 | 12.86× | 67.6580 → 1.3917 | 48.62× |
| Closure selection | 8.3302 → 0.3278 | 25.41× | 0.7816 → 0.2187 | 3.57× |
| Reassignment queue | 10.0307 → 2.0628 | 4.86× | 8.6171 → 1.7252 | 4.99× |
| Unfiltered bookings | 141.8493 → 147.9820 | 0.96× | 151.5759 → 160.1698 | 0.95× |
| Booking totals | 18.2081 → 17.7329 | 1.03× | 17.5294 → 17.3151 | 1.01× |

The observed plans explain the selective gains:

- Request history changes from a booking table scan to a search of
  `idx_bookings_request`.
- Capacity uses a covering search of `idx_bookings_active_centre`. The ordinary
  and hot-centre queries retain bound parameters `[42, "active"]` and
  `[1, "active"]` respectively.
- Without statistics, centre availability replaces an automatic partial covering
  booking index with the persistent active-centre index. With statistics, the
  baseline instead scans the existing active-request index inside its join;
  those baseline timings must not be mixed across statistics regimes.
- Closure searches the active-centre index. Reassignment scans the small flagged
  index in booking-ID order. A scan of that index is useful, not a table-scan
  regression.

The unfiltered booking query retains a table scan and was **4.3% slower without
statistics and 5.7% slower with statistics**. The run does not isolate the cause;
this remains a measured limitation to review on deployment hardware. The results
do not establish an improvement for every query.

For the large profile, 200-row write batches after `ANALYZE` measured:

| Operation | Baseline → candidate median (ms) |
| --- | ---: |
| Insert active bookings | 1.2433 → 1.7236 |
| Cancel active bookings | 1.1706 → 1.7413 |
| Reassign flagged bookings | 1.6583 → 2.4840 |

These measurements exclude durable commits, API validation and audit insertion.
Read timings measure SQL execution and full fetch, excluding ORM object creation,
JSON, HTTP and Django rendering. The candidate indexes exist during data
population, so their page allocation differs from the earlier experiment's
post-population index build. Storage counts occupied pages, not automatic file
shrinkage. Cross-run differences must not be interpreted as paired measurements.

## SQLite planner compatibility

The local verified runtime is SQLite 3.45.3 with QPSG disabled and no
`ENABLE_STAT4` compile option. The repository CI uses `ubuntu-latest` and Python
3.12 without pinning SQLite; equivalent Linux benchmark measurements were not collected locally.
These Windows results do not establish performance on every supported runtime.

Partial indexes are supported from SQLite 3.8.0, but applicability depends on the
query predicate. HeatShield already uses partial unique indexes; the new checks
exercise the actual bound application queries rather than assumed equivalent
SQL. See [SQLite partial indexes](https://sqlite.org/partialindex.html).

SQLite warns that `EXPLAIN QUERY PLAN` output can change between releases, and
planner choices can vary with SQLite versions, statistics and schema changes.
The tests therefore avoid complete plan-string equality and absolute timings;
their structural/index-use expectations should be reviewed on each supported
runtime. The benchmark records both statistics states and QPSG configuration.
See [EXPLAIN QUERY PLAN](https://sqlite.org/eqp.html) and
[query planner stability](https://sqlite.org/queryplanner-ng.html#qpstab).

## Evidence, terminal report and migration boundary

The [original exploratory measurements](booking-index-benchmark-results.json)
and [implemented-index measurements](booking-index-implemented-results.json)
are preserved as separate runs. Both files retain source hashes, settings,
distributions, exact SQL/bindings, every plan, sample and preservation result;
the implemented-index evidence additionally contains both schema inspections.
Historical source hashes describe those recorded runs, not the current working
tree. Neither file is recalculated during documentation consolidation. All comparison profiles
returned equal results, retained all business records and passed integrity and
foreign-key checks.

The [benchmark runner](../tests/benchmark_booking_indexes.py) executes fresh
benchmarks and displays a compact terminal report calculated from that execution.
The report includes dataset sizes, SQLite version, warm-ups and measured
executions, median timings, speed-up ratios, before-and-after query plans,
storage and write overhead, consistency checks and total execution time. Run:

```powershell
python -B tests/benchmark_booking_indexes.py
```

Add `--report-phase analysed` to display the statistics-enabled comparison from
the same fresh benchmark execution. The recorded JSON evidence remains available
for historical comparison; it is not loaded to generate this terminal report.
Fresh ORM databases include the indexes. Populated databases now have an
explicit combined upgrade,
[`hs_0004`](../db_migrations/versions/hs_0004_opening_hours_and_booking_indexes.py),
which follows `hs_0003` and applies both structured opening hours and these three
indexes. Startup continues to reject an older schema rather than repairing it.
Later revisions add emergency flags (`hs_0005`) and centre archival (`hs_0006`).
The recorded measurements describe the booking indexes introduced at `hs_0004`.

The combined migration validates the frozen predecessor and historical hours
before writes. It preserves all six entities, unrelated storage types,
relationships, existing indexes/triggers and request sequence metadata with
foreign keys enabled. Hours conversion, index creation and the revision marker
share one transaction and roll back together on failure. Follow the
[backup, registration, upgrade and verification procedure](../README.md#versioned-flask-database-migrations).
No existing demonstration database is claimed to have been migrated.

The subsequent combined-migration verification is recorded separately in the
[README](../README.md#tests-and-verification): the complete backend and Django
suites passed, alongside Django system and Git whitespace checks. It includes
the current index tests and migration preservation/rollback coverage. These
results do not replace or recalculate the original JSON benchmark timings.

Operational `ANALYZE` is not authorised by these experiments. It creates
statistics objects, which remain subject to strict historical-schema recognition
and require a separately reviewed procedure. Repeated warm execution does not
establish cold-cache behaviour, concurrent-writer latency or production query
frequency. Request, duplicate and AI-history plan shapes were retained; these
measurements do not justify additional indexes.
