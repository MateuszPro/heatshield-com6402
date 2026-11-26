# HeatShield - Risk Register

This document records the main risks for the HeatShield project, how likely they are, how serious they would be, who is responsible and how the team will reduce them. It is updated whenever the team identifies a new risk or problem.

Scale: Low / Medium / High.

## Risks

| ID | Risk | Likelihood | Impact | Owner | Mitigation |
|----|------|------------|--------|-------|------------|
| R01 | Overbooking: two staff members book the last available place at almost the same time and both bookings are accepted. | Medium | High | Mateusz | Check capacity and save the booking in one database transaction. Two competing requests for the final place are tested in `tests/test_booking_integrity.py::test_competing_bookings_cannot_overbook`. The AI-related case is E03 in `docs/ai-evaluation.md`. |
| R02 | Incorrect reassignment: a booking is moved to a centre that is full or closed. | Medium | High | Mateusz | Validate the destination centre's status and capacity before moving a booking. Return a clear error and let staff choose another centre manually. Tested in `tests/test_centre_operations.py::test_failed_reassignment_preserves_all_state` (closed and full destination cases). |
| R03 | Integration problems: the Flask booking API does not work correctly with the Django interface. | Medium | Medium | Mateusz and Jude | Agree the API fields and error responses early, document them in `docs/api.md` and run integration tests at the end of each Sprint. |
| R04 | Incorrect or unsafe AI suggestions, for example unsupported medical advice or a suggestion for a full or closed centre. | Medium | High | Andre | Use only fictional data and a mock or saved-output AI adapter. Flag unsafe suggestions. Staff must approve, edit or reject every suggestion before it affects a confirmed record. Test with at least 10 cases in `docs/ai-evaluation.md`. |
| R05 | Limited development time: only two short Sprints are available. | High | Medium | Whole team | Prioritise Must have stories first, keep tasks small, avoid features outside the agreed scope and review progress at each daily Scrum. |
| R06 | Security issues: the backend trusts a staff ID sent by the browser, or a malicious input reaches unrelated records. | Medium | High | Andre and Mateusz | Use the authenticated staff identity instead of an ID supplied in the request. Validate all inputs and test malicious and hostile inputs. |
| R07 | A booking change is saved but its audit record fails, so there is no record of who made the change. | Low | Medium | Mateusz | Save the booking change and its audit record in the same transaction, so that both succeed or neither is committed. |
| R08 | The AI service is unavailable or returns an invalid response. | Medium | Medium | Andre | Handle errors and invalid responses. Staff can still create and update requests and bookings manually without AI (US10a). |
| R09 | The Django interface shows a request update or cooling-space booking as successful even though the Flask API rejected it or failed, leaving staff with incorrect information. | Medium | High | Jude | Check the API status and response before showing success; display clear errors when an operation fails; refresh request or booking information only after a confirmed save; add tests for rejected updates, full or closed centres and API failure. |
| R10 | Stale or concurrent AI approval: staff approve a suggestion after the request has changed, or two staff members decide on the same suggestion at almost the same time. | Medium | High | Andre | Approval checks that the suggestion is still pending and the request has not changed since the suggestion was generated; a stale or second decision is rejected (409). Approval never creates a booking: staff book separately through the existing booking API, which keeps its own validation and transaction, so a failed booking does not undo the approval and no booking exists (team decision on PR #23). |

## Notes

- R01, R02 and R03 were identified by Mateusz for his part of the project. R04, R05, R06, R07 and R08 were proposed by Andre, and R06 and R07 build on concerns raised by Mateusz.
- The likelihood, impact and mitigation ratings are the author's first estimate and should be reviewed by the team.
- R09 was contributed by Jude and concerns incorrect success messages after failed requests or bookings in the Django interface.
- R10 was added by Andre after Mateusz's review of PR #1, and links to the US08b contract.

## How to update this document

When a new risk or problem is found, add a new row with the next ID, give its likelihood, impact, owner and mitigation, and mention the change in the Pull Request description.
