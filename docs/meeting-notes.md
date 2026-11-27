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
