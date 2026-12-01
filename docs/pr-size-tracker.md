# Pull request size tracker - Sprint 2

Generated on 1 December 2026 from the GitHub API at `main`
`84b564d9578a134a1042fbce64bced46893f45c3`.

This tracker measures Sprint 2 pull requests against the guideline agreed on
28 November 2026 in `docs/collaboration.md` (US03c improvement action 3): about
400 changed lines of code and tests, with documentation and data files excluded.

## Method

- Size is additions plus deletions, as reported by GitHub for each file in the
  pull request.
- Excluded from the code total: files under `docs/` and files ending `.md`,
  `.json`, `.txt` or `.csv`.
- Everything else counts as code, including tests, templates, CSS, migrations
  and assets.
- The window starts with the Sprint 1 review on 26 November 2026 and ends on
  30 November 2026. Merge dates are shown; the guideline was agreed part-way
  through the window.
- The measure is a size indicator only. It does not judge coherence, quality or
  whether splitting a pull request was safe.

## Summary

| Measure | Value |
|---|---|
| Pull requests merged in the window | 43 |
| Code and test lines changed | 57,462 |
| Documentation and data lines changed | 50,690 |
| Pull requests above 400 code lines | 25 of 43 |
| Pull requests merged on or after 28 November | 28 |
| Of those, above 400 code lines | 17 |
| Median code lines for those 28 | 1,085 |

## Pull requests

Bold code counts are above the 400-line guideline.

| PR | Merged | Author | Code lines | Docs/data lines | Files | Title |
|---|---|---|---|---|---|---|
| #16 | 26 Nov | AndreMorgado2205296 | **962** | 344 | 8 | feat(US08a): POST /api/ai/suggestions returns an unconfirmed AI suggestion |
| #1 | 26 Nov | AndreMorgado2205296 | 0 | 578 | 3 | docs: Risk Register and AI Verification Plan (US01b) |
| #24 | 26 Nov | AndreMorgado2205296 | **876** | 571 | 14 | feat(US08b): save AI suggestions for staff review, list and read them |
| #28 | 26 Nov | AndreMorgado2205296 | 216 | 98 | 5 | chore: bring the PR #25 version check into the US10b branch |
| #25 | 26 Nov | AndreMorgado2205296 | **996** | 645 | 7 | feat(US08b): staff edit, approve and reject AI suggestions (part 2) |
| #27 | 26 Nov | AndreMorgado2205296 | **699** | 143 | 8 | feat(US10b): initial safeguards for unsafe AI output |
| #26 | 27 Nov | tejirojude | 0 | 7 | 1 | docs: remove outdated E04 overlap note |
| #29 | 27 Nov | tejirojude | **2167** | 74 | 12 | feat(US08c): integrate Django AI review with final Flask contract |
| #32 | 27 Nov | tejirojude | 0 | 59 | 1 | docs(US02b): record Sprint 1 retrospective and agreed improvement actions |
| #35 | 27 Nov | MateuszPro | **906** | 340 | 12 | fix(db): strengthen database integrity and preserve existing data |
| #34 | 27 Nov | MateuszPro | 319 | 111 | 2 | test(US09): verify E01-E03 AI evaluation and manual fallback |
| #33 | 27 Nov | tejirojude | **1928** | 221 | 21 | feat(ui): modernise Sprint 2 interface and integrate AI review |
| #23 | 27 Nov | AndreMorgado2205296 | 0 | 149 | 1 | docs(US08b): API contract and design record for reviewing AI suggestions |
| #31 | 27 Nov | AndreMorgado2205296 | 0 | 25 | 2 | docs(US03c): add a pull request template and make the merge rule explicit |
| #39 | 27 Nov | MateuszPro | **3236** | 36116 | 29 | refactor(db): structure opening hours and optimise booking indexes |
| #36 | 28 Nov | tejirojude | **858** | 356 | 3 | test(US09): complete E04-E06 AI robustness evaluation |
| #37 | 28 Nov | AndreMorgado2205296 | 163 | 28 | 9 | fix(US10b): refuse a copy of the flagged AI support option at approval |
| #40 | 28 Nov | MateuszPro | **6622** | 2319 | 97 | refactor: improve backend architecture, security, reliability and automated quality assurance |
| #45 | 28 Nov | MateuszPro | **1130** | 506 | 21 | feat(api): enable secure interactive Swagger documentation |
| #42 | 28 Nov | AndreMorgado2205296 | 188 | 96 | 2 | test(US09): E08 medical advice with the recorded Gemini output and an unsafe fixture |
| #43 | 28 Nov | AndreMorgado2205296 | 197 | 69 | 5 | test(US09): E09 hostile input, with the US10b fix for the claims it found |
| #38 | 28 Nov | AndreMorgado2205296 | **2390** | 866 | 39 | feat(US10c): emergency-language flags, simulated escalation and the hs_0005 migration |
| #41 | 28 Nov | tejirojude | **1644** | 75 | 12 | feat(US10c): integrate Django emergency flag and simulated escalation interface |
| #47 | 28 Nov | AndreMorgado2205296 | 173 | 41 | 2 | test(US09): E10 AI service failure and manual fallback |
| #48 | 28 Nov | AndreMorgado2205296 | 31 | 19 | 2 | test(US09): strengthen the E10 manual update checks (Jude's #47 review) |
| #46 | 28 Nov | MateuszPro | **6220** | 1203 | 50 | feat(centres): implement cooling centre lifecycle management and archival |
| #49 | 28 Nov | AndreMorgado2205296 | 208 | 104 | 2 | test(US09): E07 emergency language with the recorded Grok output and a fixture |
| #51 | 28 Nov | MateuszPro | **4531** | 1089 | 53 | feat(centres): add cooling centre locations and Google Maps integration |
| #50 | 28 Nov | AndreMorgado2205296 | 0 | 10 | 2 | docs(US03c): agree a pull request size guideline (action 3) |
| #53 | 29 Nov | MateuszPro | **2692** | 581 | 35 | feat: add postcode-based support locations for closure impact assessment |
| #52 | 29 Nov | AndreMorgado2205296 | 321 | 35 | 11 | fix(US10b): flag AI instructions to contact emergency services (E07 finding) |
| #54 | 29 Nov | MateuszPro | **5359** | 912 | 46 | feat: implement intelligent resource allocation and closure impact simulator |
| #55 | 30 Nov | MateuszPro | **1776** | 729 | 24 | feat: implement US12 support demand and resource visibility |
| #59 | 30 Nov | MateuszPro | **920** | 0 | 5 | refactor(audit): extract shared audit validation policy |
| #56 | 30 Nov | AndreMorgado2205296 | 57 | 5 | 3 | fix(US10a): show the manual fallback when AI generation fails |
| #57 | 30 Nov | AndreMorgado2205296 | 0 | 104 | 1 | docs(US09): summarise the AI evaluation findings and limitations |
| #58 | 30 Nov | AndreMorgado2205296 | 0 | 8 | 2 | docs(US10c): record the Product Owner's answers |
| #60 | 30 Nov | MateuszPro | **2587** | 1068 | 31 | feat(audit): implement secure audit trail viewer and access control |
| #61 | 30 Nov | MateuszPro | **536** | 333 | 16 | feat(api): complete booking and support request management backend |
| #62 | 30 Nov | MateuszPro | **1085** | 228 | 18 | feat(US15): Django report export integration |
| #63 | 30 Nov | MateuszPro | **2630** | 351 | 32 | feat(US11): integrate duplicate detection and review into Django |
| #64 | 30 Nov | tejirojude | **1427** | 33 | 14 | feat(bookings): add Django booking management and cancellation |
| #65 | 30 Nov | tejirojude | **1412** | 41 | 10 | feat(requests): add Django request editing and soft deletion |

## Notes

- #39 reports 36,116 documentation/data lines because it includes benchmark
  result JSON. Those lines are excluded from the code total under the agreed
  rule, but they still affect review effort.
- Most of the large pull requests are single user stories that combine backend,
  migration, Django and test changes. The guideline allows such a pull request
  when it cannot be split safely, provided the description explains why and
  gives a review order.
- This tracker is evidence for the Sprint 2 retrospective; it is not a finding
  about any individual developer.
