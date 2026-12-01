# Team meeting notes

## Sprint 1 retrospective — 26 November 2026

**Purpose:** Review how the team worked during Sprint 1 and agree improvement actions for Sprint 2 ([US02b](https://trello.com/c/v8Nt0o5l)).

**Participants:** Jude Onorihewe, Mateusz Malerek and Andre Silva Morgado.

**Method:** Collaborative SWOT analysis using Mural, following Sprint Review 1. All three members contributed individual feedback and then agreed the improvement actions below.

**Supporting evidence:** The completed Mural SWOT analysis from the session.

### Individual SWOT feedback

#### Jude
- **Strengths:** Clear allocation of responsibilities, effective peer review, extensive automated testing, successful Flask and Django integration, and achievement of the core Sprint 1 objectives.
- **Weaknesses:** API contracts were not agreed early enough, backend dependencies delayed AI integration, and database compatibility caused local setup difficulties.
- **Opportunities:** Agree API contracts earlier, use mocked responses for parallel development, and improve end-to-end testing.
- **Threats:** Outstanding AI dependencies, regression defects, and database migrations affecting demonstration data.

#### Mateusz
- **Strengths:** Strong backend architecture, database integrity, GitHub Actions, and peer code reviews.
- **Weaknesses:** Technical documentation and AI-use evidence were not consistently completed alongside implementation. The missing Django request creation interface was identified late. The initial AI approval design did not account for the booking service's transaction boundaries.
- **Opportunities:** Verify complete workflows earlier, synchronise branches regularly, and review existing architecture before designing dependent functionality.
- **Threats:** Late architectural changes, unresolved AI dependencies, and insufficient time for complete AI evaluation.

#### Andre
- **Strengths:** Test-first development, human approval of AI suggestions, separation of approval and booking, and OpenAPI contract testing.
- **Weaknesses:** Some PRs were merged without approval or Trello links, stacked PRs slowed reviews, estimates were optimistic, and some review comments were missed.
- **Opportunities:** Smaller PRs, approval before merging, better evidence traceability, and reuse of recorded AI outputs for regression tests.
- **Threats:** Limitations of pattern-based AI safeguards, personal information potentially reaching a live LLM, and late API changes affecting [US08c](https://trello.com/c/F8Yad7wW).

### Agreed Sprint 2 improvement actions

All team members agreed to follow these practices. Each owner is responsible for monitoring their action.

| Improvement action | Owner | Related tasks |
|---|---|---|
| Agree API contracts before dependent development begins. | Mateusz | [US08c](https://trello.com/c/F8Yad7wW), [US10a](https://trello.com/c/KIsmxgsl) |
| Improve end-to-end testing and verify acceptance criteria earlier. | Jude | [US08c](https://trello.com/c/F8Yad7wW), [US09](https://trello.com/c/67XnrddP), [US02c](https://trello.com/c/reuqnxha) |
| Use smaller PRs, with peer approval, Trello links and test evidence. | Andre | [US03c](https://trello.com/c/Iil97qtU) |
| Synchronise feature branches regularly with main and protect existing databases during migrations. | Mateusz | [US03c](https://trello.com/c/Iil97qtU), [US01b](https://trello.com/c/kIITsk44) |
| Complete technical documentation and AI-use evidence alongside implementation. | Jude | [US03c](https://trello.com/c/Iil97qtU), [US01b](https://trello.com/c/kIITsk44), [US02c](https://trello.com/c/reuqnxha) |
| Reuse recorded AI outputs for regression testing and evaluation. | Andre | [US09](https://trello.com/c/67XnrddP) |

### Follow-up

Progress against these actions will be reviewed during the Sprint 2 retrospective under [US02d](https://trello.com/c/7CcJwwII).

### Trello references

- [US02b](https://trello.com/c/v8Nt0o5l)
- [US02c](https://trello.com/c/reuqnxha)
- [US02d](https://trello.com/c/7CcJwwII)
- [US03c](https://trello.com/c/Iil97qtU)
- [US08c](https://trello.com/c/F8Yad7wW)
- [US09](https://trello.com/c/67XnrddP)
- [US01b](https://trello.com/c/kIITsk44)
- [US10a](https://trello.com/c/KIsmxgsl)

## Sprint 2 retrospective — [date to be confirmed]

**Purpose:** Review Sprint 2 and progress against the improvement actions agreed
after Sprint 1 ([US02d](https://trello.com/c/7CcJwwII)).

**Participants:** [to confirm]

**Method:** [to confirm]

**Evidence:** [Sprint 2 increment and review](sprint2-review.md) for delivered
scope and quality results, [pull request size tracker](pr-size-tracker.md) for
the size measure, and the merged pull requests and CI runs in GitHub.

### Progress against the Sprint 1 improvement actions

The evidence below is recorded from the repository and GitHub. The team
assessment is to be agreed during the retrospective.

| Improvement action | Owner | Evidence observed | Team assessment |
|---|---|---|---|
| Agree API contracts before dependent development begins. | Mateusz | The AI review contract was recorded in `docs/ai-suggestion-review-contract.md` (#23) and the final contract was validated by the Django integration (#29). `docs/openapi.json` is checked in CI, interactive API documentation was added (#45), and the booking/request API was completed (#61). | To agree. |
| Improve end-to-end testing and verify acceptance criteria earlier. | Jude | Django-to-Flask integration tests exercise real Flask routes (`frontend/config/tests_integration.py`, `tests_bookings.py`, `tests_request_management.py`). The full Django suite is reported in `sprint2-review.md`. The US09 cases E01-E10 are replayed as automated regression tests. The booking and request management PRs added regression tests for each review finding. | To agree. |
| Use smaller PRs, with peer approval, Trello links and test evidence. | Andre | The PR template and merge rule were agreed (#31) and the 400-line guideline was recorded (#50). `docs/pr-size-tracker.md` measures the Sprint 2 pull requests: 25 of 43 are above 400 code lines, and 17 of the 28 merged on or after 28 November are above the guideline. | To agree; the guideline was not consistently met. |
| Synchronise feature branches regularly with main and protect existing databases during migrations. | Mateusz | Feature branches merged `origin/main` before completion (for example #64). Database integrity work was merged (#35), the `hs_0005` migration shipped with US10c (#38), and the backup, rehearsal and verification procedure is documented in the project instructions. | To agree. |
| Complete technical documentation and AI-use evidence alongside implementation. | Jude | `docs/ai-evaluation.md` records E01-E10 with findings and limitations (#36, #57). `docs/frontend.md` and `docs/api.md` describe the current contracts, and the Product Owner's US10c answers are recorded (#58). The report export verification record still shows every scenario as "Not run". | To agree; one verification record is outstanding. |
| Reuse recorded AI outputs for regression testing and evaluation. | Andre | `docs/ai-recorded-outputs.md` holds the recorded outputs. `tests/test_ai_evaluation_e01_e03.py` and the E04-E10 test modules replay them, including the E07-E10 fixtures added in Sprint 2. | To agree. |

### Retrospective discussion

To be recorded during the retrospective: what went well, what to improve, and
the agreed actions for the next sprint with owners and related tasks. The table
above is the factual starting point; it does not record a team assessment.

### Follow-up

Progress against these actions will be reviewed at the next retrospective.
Update US02c and US02d only after the review and retrospective evidence has been
recorded and agreed.
