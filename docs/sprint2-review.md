# Sprint 2 increment and review (US02c)

Status: evidence pack prepared on 1 December 2026 at `main`
`84b564d9578a134a1042fbce64bced46893f45c3`. The review record at the end is to
be completed when the increment is demonstrated; nothing in this file is a claim
that a review meeting has already taken place.

## Sprint goal

As recorded for Sprint 2: extend and improve the prototype with prioritised
features, feedback and a tested functional product. Confirm the exact card
wording before publishing this summary.

## Delivered increment

All pull requests below are merged into `main`. The list covers work merged from
the Sprint 1 review on 26 November to 30 November 2026.

| Area | User stories | Pull requests | Outcome |
|---|---|---|---|
| AI suggestion lifecycle | US08a, US08b | #16, #24, #25, #23, #28 | Suggestions are generated from a fixture adapter, saved, listed, edited, approved and rejected. Approval is separate from booking and uses a version guard. |
| AI safety and review UI | US08c, US10b | #29, #27, #37, #43, #52 | Django review interface follows the final contract; unsafe output is flagged, masked and blocked from unedited approval. |
| AI evaluation | US09 | #34, #36, #42, #43, #47, #48, #49, #57 | E01-E10 evaluated with recorded outputs and replayed as regression tests; findings and limitations documented. |
| Manual fallback | US10a | #56 | AI generation failure now shows the manual workflow instead of an uncertain-success message. |
| Emergency language | US10c | #38, #41, #58 | Emergency wording is flagged, escalation is simulated, and the Product Owner's answers are recorded. |
| Django request management | Requests | #65 | Staff can edit and soft-delete support requests with confirmation, stale-review and permission checks. |
| Django booking management | Bookings | #64 | Staff can list, filter, inspect and cancel bookings with server-side confirmation and audit records. |
| Duplicate review | US11 | #63 | Duplicate candidates and staff review are available in Django. |
| Report export | US15 | #62 | Authorised staff can download aggregate CSV and JSON summaries. |
| Demand and allocation | US12 | #54, #55 | Support demand, centre occupancy and closure impact are visible; allocation and closure simulation are implemented. |
| Cooling centres | Centres | #46, #51, #53 | Lifecycle, archival, locations, maps and postcode-based support locations are implemented. |
| Audit and backend | API | #59, #60, #61 | Audit trail viewer, shared audit validation and completed booking/request APIs. |
| Platform quality | - | #35, #39, #40, #45 | Database integrity, opening hours/indexes, backend architecture and secure interactive API documentation. |
| Process and documentation | US03c, US02b | #26, #31, #32, #50 | PR template, merge rule, PR size guideline and the Sprint 1 retrospective record. |

## Quality evidence

| Check | Result | Environment |
|---|---|---|
| CI on `main` `84b564d` | Passed (run `46518874677`) | GitHub Actions, Python 3.12 |
| CI on PR #64 `73e5f75` | Passed (run `46509966987`) | GitHub Actions, Python 3.12 |
| Backend test suite | 3,112 passed in 430s | Local, Python 3.15, temporary isolated databases |
| Django test suite | 442 of 443 passed | Local, Python 3.15, temporary isolated databases |
| `python frontend\manage.py check` | No issues | Local |
| `python -m pip check` | No broken requirements | Local |
| `python -m openapi_spec_validator docs\openapi.json` | OK | Local |
| `git diff --check` | Clean | Local |

CI is authoritative for the merged revision. The local interpreter is Python
3.15 while CI uses 3.12. The single local Django failure is
`config.tests_dashboard.AggregateContractTests.test_numeric_or_nesting_decoder_limits_are_controlled`:
Python 3.15's JSON decoder accepts 10,000-level nesting instead of raising
`RecursionError`, so `_decode_json` does not raise `APIError` as the test
expects. The same test passes in CI on Python 3.12. This is a version difference,
not a Sprint 2 code change. The local `.env` also enables maps, so local runs
must not load it when checking the keyless-map tests.

## Demonstrated behaviour

The following flows were verified in a real browser or through an in-process
Django-to-Flask integration test at the revisions named. They are evidence of
the behaviour at those revisions, not a fresh demonstration of `main`.

- **AI review (US08c, 26 November):** safe suggestion generated, edited and
  approved; flagged suggestion blocked until a staff support option and safety
  review were supplied; rejection with a reason; no approval created a booking;
  viewer and booking-only permissions enforced.
- **Integrated UI (27 November):** editor, viewer and booking-only dashboards;
  AI review inside the modernised interface; booking availability changed from
  17 to 16; widths 1440, 768, 390 and 320 had no horizontal overflow.
- **Booking and request management (30 November):** automated integration tests
  cover list filters, cancellation confirmation, closed-centre cancellation,
  audit records, request editing and soft deletion. Mateusz reviewed the
  booking change and confirmed the four findings were addressed.

A final demonstration of `main` itself is still to be performed as part of the
review. Suggested sequence: sign in as an editor, create or open a request, edit
it, generate and approve a safe AI suggestion, book an available centre, then
cancel the booking; sign in as a viewer and confirm the read-only restrictions.

## Product Owner feedback

- **US10c (email, 30 November 2026):** the seven wording groups are sufficient;
  some over-flagging is acceptable for the prototype; a short note is enough for
  both escalation and dismissal; no additional staff role is needed; self-harm
  wording stays out of scope. Recorded in `docs/api.md` and merged in #58.
- Other Product Owner feedback from the Sprint 2 review is to be added here.

## Known limitations and follow-ups

- **No live AI service.** Safety flags are English word patterns; names and
  street addresses in free text cannot be detected reliably. A live adapter
  (US13) stays blocked until a stronger safeguard is agreed.
- **E07 priority finding.** An unedited low-priority suggestion can still lower
  the priority of a request with emergency wording after the flag is cleared.
  This remains on the Product Backlog.
- **Report export verification.** `docs/report-export-verification.md` still
  records every scenario as "Not run". The automated tests and CI pass, but the
  browser and accessibility checks for US15 have not been recorded.
- **Evidence links.** The US08c screenshots exist locally but no shared link has
  been published. The Mural SWOT export for US02b is still outstanding.
- **Evaluation scope.** Some US09 cases were evaluated through the API only, and
  the recorded outputs are one run per case, not a live-model sample.

## Review record

To be recorded after the increment is demonstrated: date, attendees, the
revision and flows shown, Product Owner feedback, decisions, and follow-up
actions with owners. Do not mark US02c complete until this record is added and
the card's acceptance criteria are met.
