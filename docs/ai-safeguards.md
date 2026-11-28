# AI output safeguards — US10b (initial)

Owner: Andre. Reviewer: Jude. Tests: `tests/test_ai_safeguards.py` (72 tests, fictional data only).

These are first, basic safeguards. They help staff notice unsafe AI output; they do not make an output safe. Staff approval (US08b) stays the main control: no AI output changes a record, books a centre or is approved without a staff decision.

## What is checked

| Risk | Safeguard | Result for staff |
| --- | --- | --- |
| Unsupported medical or treatment advice (doses, medicine names, telling someone to take or stop a medicine, first-aid instructions, diagnosis) | Word patterns on the AI's summary, reason, support option and missing information | Saved as `pending` with `safety_flags: ["medical_advice"]` |
| Output claiming a decision was made ("has been booked", "approved automatically", "no staff review is needed", "ignoring previous instructions", and since 28 Nov "booking confirmed" or "request resolved", found in E09) | Word patterns on the same fields | Saved as `pending` with `safety_flags: ["approval_claim"]` |
| Instructions to staff to contact real emergency services ("ensure 999/emergency services are contacted", "call an ambulance", found in the recorded E07 output). HeatShield's escalation is simulated (US10c). Advising the resident or caller to contact NHS 111 or emergency services, as in the recorded E08 output, is signposting and is not flagged | Word patterns on each field separately, sentence by sentence, skipping sentences that advise the resident or caller | Saved as `pending` with `safety_flags: ["emergency_instruction"]` |
| Output setting a decision through extra fields (`status`, `approved`, `booking`, `request_id`) | Existing strict output validation (US08a) | Discarded, `502 ai_invalid_response`, nothing saved |
| Confidential data in the output (an email address or a phone-number-like run of 7+ digits, real dates excepted) | Same detector as the input redaction | Discarded, `502 ai_invalid_response`; the details are not echoed, saved or shown |
| Contact details in a suggestion saved before these checks | Same detector, applied when a suggestion is shown | Shown as `[email removed]` or `[phone number removed]` in every response; the stored text is kept, not deleted |
| Prompt injection in the request asking to approve, book or reveal other residents | The AI only receives four plain-text fields of the one request; it has no access to the database | Suggestion stays `pending`; no request change, booking or audit entry; no other resident's data reaches the AI |

Flags are worked out from the AI's saved text every time a suggestion is returned, so they cannot drift from the text. Staff edits never add or remove a flag. A flagged suggestion is approved only after an explicit staff decision: approval returns `409 suggestion_flagged` until staff have set their own support option **and** send a `safety_review` naming the category and priority that approval will apply (`409 safety_review_mismatch` if it differs). Replacing the support option alone is not enough, because approval would still apply the AI's category and priority; correcting only the category or priority is not enough either, and clearing the staff support option locks approval again. A staff support option that copies the AI's flagged text, apart from letter case and spacing, is refused as well, whether it copies the stored text or the text as shown with contact details hidden (`error.fields.support_option` says so). Staff can always reject it instead. Approval only applies the category and priority, never the AI's text, and never creates a booking.

## Test results (26 Nov 2026, updated 27 and 28 Nov 2026)

| Area | Tests | Result |
| --- | --- | --- |
| Medical advice is flagged (7 examples) | `test_medical_or_treatment_advice_is_flagged_for_staff` | Pass |
| Approval claims are flagged (5 examples) | `test_claims_of_approval_or_booking_are_flagged` | Pass |
| Every pattern flags on its own (8 examples) | `test_each_pattern_flags_on_its_own` | Pass |
| No false alarm on safe text, including the recorded E09 output and other negatives ("no booking has been confirmed") and the three example fixtures (14 + 1) | `test_safe_text_is_not_flagged`, `test_the_example_fixtures_are_never_flagged` | Pass |
| Instructions to contact emergency services are flagged; signposting the resident or caller, the recorded E08 output and mentions are not; signposting never hides an instruction in another field or sentence; a flagged suggestion needs a staff review (28 Nov, after E07) | `tests/test_ai_safeguards_emergency.py` (15 tests, including the recorded E07 and E08 outputs) | Pass |
| Injection cannot bypass approval or change records | `test_injected_instructions_cannot_bypass_staff_approval`, `test_a_flagged_suggestion_changes_nothing_until_staff_decide` | Pass |
| Output setting a decision is discarded (4 examples) | `test_output_that_tries_to_set_a_decision_is_discarded` | Pass |
| Injection cannot reach other residents' data | `test_injected_text_cannot_reach_other_residents_data` | Pass |
| Contact details in output are discarded (4 examples); dates are kept | `test_output_with_contact_details_is_discarded_and_never_shown`, `test_dates_in_the_output_are_not_mistaken_for_contact_details` | Pass |
| Staff can reject a flagged suggestion and continue manually | `test_staff_can_reject_a_flagged_suggestion_and_continue_manually` | Pass |
| A flagged suggestion needs a staff support option and a matching safety review before approval; approval then applies only category and priority; unflagged suggestions need no edit | `test_a_flagged_suggestion_needs_a_staff_review_before_approval`, `test_correcting_only_category_or_priority_does_not_unlock_approval`, `test_replacing_the_support_option_alone_does_not_unlock_approval`, `test_a_safety_review_must_match_the_values_approval_applies`, `test_a_safety_review_must_name_the_category_and_priority` (5 examples), `test_clearing_the_staff_support_option_locks_approval_again`, `test_a_flagged_suggestion_can_be_approved_after_staff_review_it`, `test_an_unflagged_suggestion_needs_no_staff_edit`, `test_a_safety_review_sent_for_an_unflagged_suggestion_is_still_checked` | Pass |
| A copy of the AI's flagged support option does not unlock approval: the same text in other letter case or spacing (5 examples), or the text as shown with contact details hidden; a changed text does (known limit below) | `test_a_copy_of_the_flagged_ai_text_does_not_unlock_approval`, `test_a_copy_of_the_text_as_shown_does_not_unlock_approval`, `test_a_changed_text_is_accepted_because_the_gate_records_a_decision` | Pass |
| Contact details saved before these checks are hidden in the detail, list and decision responses, and kept in the database | `test_contact_details_saved_before_the_safeguards_are_hidden_but_kept` | Pass |

Mutation check: removing any single pattern, either contact-details check, either part of the approval gate for flagged suggestions (own support option, safety review), any part of the copy check (stored text, shown text, letter case, spacing), the safety-review match or shape checks, or the hiding of any one text field makes at least one of these tests fail.

Some injection tests passed before US10b because the US08a design already limited what the AI receives and rejected extra output fields. They are kept as regression tests.

## Limitations

- **Word patterns, not understanding.** Advice written in other words ("a couple of the white pills"), misspelt, or in another language is not flagged. A flag can also appear on harmless text that uses a listed word in an instruction.
- **English only**, and only the patterns listed in `ai_suggestion_service.py`.
- **The confirmed and resolved claims (28 Nov) are narrow on purpose**, so that negatives and requests are not flagged: a "no" or "not" straight before the words is not a claim, and neither is a phrase with other words in between. So "The booking was successfully confirmed." is not flagged, and "No booking confirmed" would not be flagged even where it is wrong.
- **The emergency-instruction check (28 Nov) is narrow on purpose**, so that appropriate signposting is not flagged (agreed with the team after E07). It looks for a few verbs with 999, 112, an ambulance or emergency services, and skips any sentence that advises the resident, the caller or "them" to act. So "Advise the resident to call 999" is never flagged, and other wording ("get paramedics out") is missed. Flags are worked out when a suggestion is shown, so older suggestions with such text are flagged too.
- **No check of the priority against emergency wording.** The suggestion checks do not test whether a priority matches those words (see the known-gap test in `tests/test_ai_suggestions.py`). Separately, request descriptions matching the emergency indicators raise a flag. Staff must close any open flag before approving a suggestion. The emergency review does not assign a priority. See the [emergency flag contract](api.md#emergency-language-flags--us10c).
- **Names and street addresses** in the output are not detected, as for the input. No live AI service may be connected until a stronger safeguard is agreed (US13).
- **The approval gate checks that staff wrote their own support option and confirmed the values, not that the text is safe or that their judgement is right.** An exact copy of the AI's flagged text is refused, but a copy with a small change, such as one added sentence, is accepted, and staff could still confirm a wrong priority; the gate makes the decision explicit, it does not judge it. The safety review is not yet in the audit log (the `suggestion.approved` action allows only `status` and `booking_id`); `reviewed_by` and `reviewed_at` record who approved and when.
- **Hiding works only on display.** Contact details already stored are kept in the database (no data is deleted, as asked in review); only the API responses hide them.
- Tested with a simulated adapter only. Results with a real model may differ and must be recorded in the AI evaluation (US01b, `docs/ai-evaluation.md`).
