# Closure impact allocation evaluation

The optimiser and greedy baseline achieved the same coverage and operational-priority counts on every production-shaped fictional dataset below. In the scarce-capacity case the optimiser reduced assignments requiring manual location assessment from ten to seven. On the typical fully located dataset it reduced total straight-line distance for the same 18 bookings. Both methods tied on the completely coincident and completely unlocated datasets.

## Correctness evidence

`tests/test_allocation.py` enumerates every possible outcome for each booking in a small problem, including leaving it unallocated. It discards assignments exceeding a centre's capacity. It ranks the remainder directly by flow, urgent, high and medium counts, fewer unknown distances and smaller total known metres. The oracle does not call the production scoring, shortest-path or graph code. It compares the best tuple and independently checks the returned pairs, unique booking IDs and per-centre totals.

The production implementation matched the exhaustive optimum for all **1,200** seeded problems. Seed 108 generates 0–5 bookings and 0–3 centres, capacities between one and three, all four priority levels, missing distances and costs up to the geographical bound. Trials alternate dense and potentially sparse feasibility. Pure tests also exercise reversed input ordering, ties, empty graphs, interrupted work, malformed inputs, all missing-coordinate combinations, antipodes, zero coordinates, metre rounding and public 100-metre rounding. These tests were written first. The initial invocation failed because the production engine did not exist. The completed pure suite passed 21 tests.

A two-booking, two-centre fixture has distance rows `[1,2]` and `[2,5]` metres, equal priority, and one place per centre. The cheapest initial edge costs one metre. Keeping it forces a five-metre second assignment. The residual network reverses it and selects two two-metre edges, giving four metres overall. The greedy plan totals six metres. This case detects an implementation that fails to reconsider previous assignments.

## Reproduce the experiment

From the feature worktree, with its existing Python dependencies available, run:

```text
python -B -m pytest -q -p no:cacheprovider tests/test_allocation.py
python -B tests/benchmark_closure_impact.py --rounds 21 --workspace
```

The benchmark prints JSON lines with stage timings, objectives and memory samples. It creates fresh temporary SQLite databases, an ephemeral signing key and a fictional staff account. The workspace measurement starts Flask on a loopback ephemeral port and uses Django's real session, token issuance, HTTP transport, payload validation and template rendering. The separate Flask measurements use its in-process test client. Omitting `--workspace` runs the backend and solver measurements alone.

The recorded run used Windows 11 build 26300, Intel Core i9-13905H, approximately 63.7 GiB usable RAM, Python 3.12.6, SQLite 3.45.3 and rollback journalling (`delete`). The candidate was based on `44ccdd11daa3558738d3c752dda31d5de4dade5a`. Input is generated with seed 108, urgent/high/medium/low in repeating booking-ID order, finite fictional positions and deterministic capacity distribution. Mixed profiles omit every fifth resident and every seventh destination position, starting with the first. The tied profile shares one point across all entities. Capacities are even apart from the max-bookings profile, where places beyond the first per centre go to a single unlocated centre. That profile also has 1,000 excluded centres and 5,000 cancelled booking records.

The script performs one warm-up per pure solver, Flask route and Django workspace, followed by 21 measured iterations per profile using `perf_counter_ns`. Pure timings alternate algorithm order. The API uses the actual production order of SSAP followed by greedy. Reported p95 is the nearest-rank twentieth sample of 21 sorted observations. Peak Python allocations for pair construction and SSAP are measured in a separate `tracemalloc` pass. This excludes the databases and framework memory. Result sizes are uncompressed observations and may vary with timing field lengths and presentation changes.

## Outcomes

Metres in this table come from the private mathematical component on controlled fictional fixtures. The ordinary API independently rounds each known distance and the known-distance total to 100 metres, with halfway values rounding upwards. Staff see the privacy-rounded distances converted to miles (mi), with two decimal places, “Under 0.04 mi” for a known value rounding to zero, and a separate missing-location state for unknowns. The internal measurements and the API contract remain in metres.

| Profile | Bookings × centres | Free places | Flow | Allocated urgent/high/medium/low | Unknown SSAP / greedy | Total known metres SSAP / greedy |
|---|---:|---:|---:|---|---:|---:|
| Empty | 0 × 0 | 0 | 0 | 0/0/0/0 | 0 / 0 | 0 / 0 |
| Typical, all known | 18 × 6 | 20 | 18 | 5/5/4/4 | 0 / 0 | 176,376 / 202,969 |
| Scarce, mixed | 64 × 32 | 32 | 32 | 16/16/0/0 | 7 / 10 | 136,355 / 160,091 |
| Dense, all tied | 64 × 32 | 64 | 64 | 16/16/16/16 | 0 / 0 | 0 / 0 |
| Dense, all unknown | 64 × 32 | 64 | 64 | 16/16/16/16 | 64 / 64 | 0 / 0 |
| Max bookings and pairs, mixed | 128 × 16 | 90 | 90 | 32/32/26/0 | 77 / 77 | 25,456 / 153,727 |
| Work boundary, all known | 115 × 14 | 114 | 114 | 29/29/29/27 | 0 / 0 | 940,964 / 1,120,968 |

Every eligible resident can use any operational destination. Both algorithms therefore fill exactly the smaller of the eligible population and available places, with the same priority counts. Where places are scarce, the known booking populations can differ even when the number of known assignments is equal. A shorter aggregate for a different population cannot establish a percentage saving for the same journeys. The typical profile has the same known population in both plans. Its publicly rounded totals are displayed as approximately 109.61 mi and 126.14 mi, a reduction of approximately 13%. The dense all-unknown profile illustrates why zero known metres and zero travel are different observations.

## Timing and operating envelope

All columns containing times use milliseconds. Solver columns are medians from the pure engine. The Flask and Django columns show median / p95. The Django measurement includes the real Flask HTTP round trip and both server-rendered plans. Browser layout, interaction and asset retrieval are outside that measurement.

| Profile | SSAP | Greedy | Flask | Django | JSON bytes | Traced pure peak bytes |
|---|---:|---:|---:|---:|---:|---:|
| Empty | 0.001 | 0.001 | 5.556 / 7.579 | 45.422 / 100.111 | 1,055 | 944 |
| Typical | 1.093 | 0.111 | 18.934 / 24.459 | 58.643 / 97.066 | 8,412 | 41,668 |
| Scarce | 5.170 | 0.218 | 16.812 / 20.399 | 78.100 / 93.006 | 31,683 | 618,736 |
| Dense tied | 11.955 | 0.254 | 38.587 / 44.420 | 122.468 / 147.668 | 29,282 | 606,312 |
| Dense unknown | 14.858 | 0.271 | 20.603 / 30.713 | 75.349 / 90.760 | 29,602 | 570,424 |
| Max bookings and pairs | 23.001 | 0.278 | 51.470 / 99.918 | 132.774 / 224.763 | 48,866 | 641,280 |
| Work boundary | 16.006 | 0.362 | 44.635 / 51.989 | 88.237 / 129.720 | 41,138 | 523,604 |

For the max-bookings-and-pairs profile, median snapshot acquisition, distance/input preparation and JSON serialisation took 7.485, 7.665 and 0.467 ms. Complete server-rendered HTML was 209,585 bytes on that observed run. The query planner chose `idx_bookings_active_centre` and the request primary key for the affected-booking query. Its occupancy plan scanned the centres and used the active-booking covering index per centre. The read timeout remains important because the open-centre candidate scan may grow even when few alternatives qualify.

The release envelope combines **all** of these limits. At most 128 affected bookings, 32 eligible centres, 2,048 feasible booking–centre pairs, 400,000 estimated residual-edge inspections, 512 KiB serialised API data and three seconds of service work are permitted. For eligible bookings (N), centres (C), feasible pairs (K=NC) and possible allocations (F), the structural estimate is `2 × (F+1) × (N+C+K)`. The 115 × 14 case with 114 places requires 399,970 estimated inspections. A 115th place at that same size crosses the guard. The 128 × 16 case fits at 90 places. The Cartesian product of the individual maxima does not fit. These tests support keeping the provisional limits on this deployment class. They do not supply an execution-time guarantee on every host.

In the work-boundary dataset the benchmark released a real authenticated booking-create operation and a simulation together, using separate Flask contexts and SQLite connections. It cancelled the newly created booking using the real endpoint before each subsequent sample. All 21 pairs overlapped, every creation returned 201 and all cleanup cancellations returned 200. The concurrent simulation's median / p95 was **38.308 / 52.150 ms**. Booking creation alongside it took **40.048 / 54.183 ms**, compared with **16.383 / 18.181 ms** in the interleaved isolated baseline. Simulation adds measurable contention even after its read transaction ends. Keep one in-flight simulation per process and promptly reject overlapping simulation requests.

These samples cover single-process local operation, successful requests, fictional distributions and representative boundary configurations. Scheduling, cache state, worker count, disk, locks, input distributions and network conditions affect the tail. A structural edge bound excludes sorting, heap operations, read scans, serialisation and slow clients. Deadline, SQL, response-size and concurrency guards complement it. Rerun this harness before raising limits or adopting a different deployment configuration. CI correctness tests avoid timing-ratio assertions.

## Engineering decision record

AI-assisted design proposed the mixed-radix cost scaling, reversal witness, explicit snapshot and field allowlists. The implementation places the mathematical module in `backend/allocation.py` because importing the Flask package initialises its web layer. Independent enumeration, permutation tests and the controlled measurements above test the implemented decisions. Earlier reference experiments supplied during design were separate from this evidence.

Staff retain the final reassignment decision. Known locations and shorter journeys may win within an equally prioritised group when places are scarce. Coarsening public distances reduces precision while leaving derived geographical information sensitive. Peer review, hosted CI and observed manual usability checks must be recorded by those performing them before the assessment treats them as completed.
