# HeatShield — booking index GREEN implementation

## Implementation and verification

The three approved indexes are now declared on `Booking` in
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

The original metadata-stage verification on 27 November 2026 produced
**25 passing focused tests in 6.33
seconds**. These retain the original 18 schema, behaviour and query cases,
including the three former RED assertions, and add seven experiment safeguards.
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

The [experiment helpers](../tests/booking_index_helpers.py) now start with an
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
$indexTestDirectory = Join-Path ([System.IO.Path]::GetTempPath()) ("heatshield-index-green-" + [guid]::NewGuid().ToString("N"))
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp $indexTestDirectory tests/test_booking_index_schema.py tests/test_booking_index_behaviour.py tests/test_booking_index_queries.py tests/test_booking_index_experiment.py
& .\.venv\Scripts\python.exe -B tests/benchmark_booking_indexes.py
```

Use a fresh `--basetemp` directory because pytest manages its contents. The
benchmark always creates new temporary databases, accepts no database path, and
prints the JSON evidence location and the live terminal report. It does not save
a static report or overwrite any recorded evidence under `docs/`.

## Recorded results

The new run used Python 3.12.6, SQLAlchemy 2.0.58 and SQLite 3.45.3 on Windows 11.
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
JSON, HTTP and Django rendering. The candidate indexes now exist during data
population, so their page allocation differs from the earlier experiment's
post-population index build. Storage counts occupied pages, not automatic file
shrinkage. Cross-run differences must not be interpreted as paired measurements.

## SQLite planner compatibility

The local verified runtime is SQLite 3.45.3 with QPSG disabled and no
`ENABLE_STAT4` compile option. The repository CI uses `ubuntu-latest` and Python
3.12 without pinning SQLite; its runtime and these new checks were not executed
locally. No result here establishes that every supported environment passes.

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

The [original preparation document](booking-index-performance.md) and
[original measurements](booking-index-benchmark-results.json) are preserved.
The [separate GREEN JSON evidence](booking-index-green-benchmark-results.json)
contains both schema inspections, source hashes, settings, distributions, exact
SQL/bindings, every plan, sample and preservation result. All comparison profiles
returned equal results, retained all business records and passed integrity and
foreign-key checks.

The [benchmark runner](../tests/benchmark_booking_indexes.py) executes fresh
benchmarks and displays a compact terminal report calculated from that execution.
The report includes dataset sizes, SQLite version, warm-ups and measured
executions, median timings, speed-up ratios, before-and-after query plans,
storage and write overhead, consistency checks and total execution time. Run:

```powershell
& .\.venv\Scripts\python.exe -B tests/benchmark_booking_indexes.py
```

Add `--report-phase analysed` to display the statistics-enabled comparison from
the same fresh benchmark execution. The recorded JSON evidence remains available
for historical comparison; it is not loaded to generate this terminal report.
Fresh ORM databases include the indexes. Populated databases now have an
explicit combined upgrade,
[`hs_0004`](../db_migrations/versions/hs_0004_opening_hours_and_booking_indexes.py),
which follows `hs_0003` and applies both structured opening hours and these three
indexes. Startup continues to reject an older schema rather than repairing it.
André's emergency work follows as `hs_0005` and is not implemented here.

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

The original metadata-stage changed files were `models.py`, the schema/behaviour/query index tests, the
new experiment-guard test, the shared experiment helper and the benchmark runner.
The retained documentation artefacts are this document and the GREEN benchmark
JSON; the terminal report is generated by the benchmark runner. The original
preparation document and JSON were not modified. At that stage, removing only
the five new index-declaration lines reproduced the pre-existing Phase 2
`models.py` hash; all other Phase 2 files and protected databases/backups also
retained their original hashes. Those recorded checks and JSON measurements
remain historical evidence, not results recalculated for the combined migration.
