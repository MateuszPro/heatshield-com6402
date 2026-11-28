# AI suggestion review — US08b API contract and design record

Status: implemented in PR #24 (US08b part 1), PR #25 (US08b part 2) and PR #27 (US10b). The current reference for these endpoints is `docs/api.md` and `docs/openapi.json`; if this file disagrees with them, they are right. This file describes the contract as implemented and keeps the design decisions behind it in the design history at the end. As `docs/api.md` says, no live AI service may be connected until a stronger safeguard is agreed (US13); until then the feature is used with fictional data only.

Builds on US08a (`POST /api/ai/suggestions`, PR #16). Errors use the existing envelope: `{"error": {"code": "...", "message": "..."}}`.

## Endpoints

| Method | Path | Purpose | Permission |
| --- | --- | --- | --- |
| POST | `/api/ai/suggestions` | Generate and save a pending suggestion for one request | `requests:write` |
| GET | `/api/ai/suggestions` | List suggestions (filters: `request_id`, `status`) | `requests:read` |
| GET | `/api/ai/suggestions/{id}` | Read one suggestion | `requests:read` |
| PATCH | `/api/ai/suggestions/{id}` | Staff edit category, priority or support option | `requests:write` |
| POST | `/api/ai/suggestions/{id}/approve` | Approve; apply values to the request (never books) | `requests:write` |
| POST | `/api/ai/suggestions/{id}/reject` | Reject with a reason | `requests:write` |

Change from US08a: `POST /api/ai/suggestions` now saves the suggestion, so it needs `requests:write` and returns `201`.

## Suggestion object

The AI's original values are never changed. Staff edits are kept separately in `staff_values`.

```json
{
  "id": 7,
  "request_id": 12,
  "status": "pending",
  "source": "test_fixture",
  "summary": "Resident feels unwell from the heat at home and asks for help.",
  "category": "cooling_space",
  "priority": "medium",
  "reason": "Heat at home with feeling unwell suggests a cooling space may help.",
  "support_option": "Staff to confirm the resident's exact address before choosing a centre.",
  "missing_information": ["exact address or current location"],
  "staff_values": null,
  "created_at": "2026-11-26T10:00:00.000Z",
  "created_by": "fictional-staff-7",
  "edited_by": null,
  "edited_at": null,
  "reviewed_by": null,
  "reviewed_at": null,
  "rejection_reason": null,
  "request_updated_at": "2026-11-26T09:55:00.000Z",
  "safety_flags": []
}
```

- `status`: `pending`, `approved` or `rejected`. Approved and rejected are final.
- `category` and `priority` may be `null` (not assessed); `missing_information` then says what staff must find out.
- `staff_values`: `null` until someone edits; then `{"category": ..., "priority": ..., "support_option": ...}`, where a field that was not edited is `null`. If staff clear every edited field, `staff_values` goes back to `null`.
- `edited_at` is also the suggestion's version: every edit gives a strictly later value, and edit, approve and reject must send it back as `expected_edited_at` (see below).
- `safety_flags` (US10b) lists `medical_advice`, `approval_claim` and/or `emergency_instruction` (added on 28 Nov after E07) found in the AI's own text, in that order; empty when none.
- Email addresses and phone-number-like digits in the AI's text are shown as `[email removed]` or `[phone number removed]` (US10b); the stored text is kept.
- `edited_by` and `reviewed_by` are staff user IDs, as in duplicate reviews. `created_by` is the staff user who generated the suggestion.
- `request_updated_at` is the request's `updated_at` when the AI assessed it. Approval is refused if the request has changed since then (see below).
- There is no `booking_id`: a suggestion never creates or records a booking.
- Text written by staff (`staff_values.support_option`, `rejection_reason`) is never sent to the AI.

## POST /api/ai/suggestions

Body: `{"request_id": 12}` only, as in US08a.

- `201` with the suggestion object and a `Location` header.
- `409 request_not_open` when the request is not `open` or `in_progress`.
- `409 request_changed` when the request was edited (including closed) while the AI was assessing it. Nothing is saved; staff can try again.
- `409 suggestion_already_pending` when the request already has a pending suggestion. Only one pending suggestion per request. The existing ID is returned as `error.existing_suggestion_id`: `{"error": {"code": "suggestion_already_pending", "message": "...", "existing_suggestion_id": 7}}`.
- As in US08a: `400` invalid body, `404 request_not_found`, `409 request_description_missing`, `502 ai_invalid_response`, `503 ai_unavailable`. Nothing is saved on any error.

## GET /api/ai/suggestions

Query: `request_id` (optional), `status` (optional: `pending`, `approved`, `rejected`).

- `200` with `{"count": 2, "results": [...]}`, newest first. Without `status`, approved and rejected suggestions are included, so the request page can show the review history.
- `400` for an unknown, repeated or invalid query parameter.
- Suggestions of a soft-deleted request are not listed. Reading, editing, approving or rejecting one returns `404 request_not_found`.

## GET /api/ai/suggestions/{id}

- `200` with the suggestion object; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted.

## Version check for edit, approve and reject

Every body includes `expected_edited_at`: the suggestion's `edited_at` exactly as staff saw it, or `null` if it had never been edited. If someone has edited the suggestion since, nothing is saved and `409 suggestion_changed` is returned; staff reload it and decide on the current values. A missing or non-text value is `400`. This follows the same idea as `expected_request_updated_at` in duplicate reviews.

## PATCH /api/ai/suggestions/{id}

Body: `expected_edited_at` and a non-empty subset of `{"category", "priority", "support_option"}`. Values use the same rules as AI output (category and priority from the request API's lists; support option 1–200 characters). `null` clears that staff value, so the AI's value applies again.

- `200` with the full updated suggestion object; `edited_by` and `edited_at` are set.
- `400` invalid body or unknown field; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`; `409 suggestion_changed`.
- Audited as `suggestion.edited` when the category or priority staff would approve changes; the audit allowlist for that action (`status`, `category`, `priority`, `centre_id`) stays as it is. An edit of the support option alone writes no audit event, because free text is never copied into the audit log and the audit writer refuses an unchanged before/after. It is recorded only as the suggestion's latest `edited_by` and `edited_at`, which the next edit overwrites, so it is not a permanent edit event (see Known limitations).

## POST /api/ai/suggestions/{id}/approve

Body: `{"expected_edited_at": ...}`, plus `"safety_review": {"category": ..., "priority": ...}`, which a flagged suggestion needs (step 3), and nothing else. Approval never creates a booking.

1. For category and priority, the staff value is used where there is one, otherwise the AI's value, field by field.
2. If either is still `null`, approval is refused with `409 suggestion_not_ready`.
3. If the suggestion has `safety_flags`, approval is refused with `409 suggestion_flagged` (US10b) until staff have set a staff support option (`staff_values.support_option`) **and** the body has a `safety_review` naming the category and priority from step 1; `error.fields` says which is missing. A `safety_review`, whenever it is sent (also for an unflagged suggestion), must equal those values, otherwise `409 safety_review_mismatch` (Jude's review on PR #27). This guarantees that a flagged suggestion is approved only after an explicit staff override of the support option and an explicit confirmation of the category and priority that will be applied; nothing is applied automatically, and approval never books. A staff support option that copies the AI's flagged support option, apart from letter case and spacing (either the stored text or the text as shown with contact details hidden), does not count: approval is refused with `409 suggestion_flagged` and `error.fields.support_option`, and the suggestion, including the staff copy, is left unchanged (#37). A different text is still not proof that it is safe: the gate records a staff decision, it does not judge it (see Limitations in `docs/ai-safeguards.md`).
4. Approval is refused with `409 request_not_open` if the request is no longer `open` or `in_progress`, and otherwise with `409 request_changed` if the request's `updated_at` is no longer the suggestion's `request_updated_at`. Both checks run inside the write transaction, in that order.
5. The request's category and priority are updated and the suggestion is marked approved, in one transaction. The request's status is not changed.

- `200` with the suggestion object (`status: "approved"`, `reviewed_by`, `reviewed_at`).
- `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`; `409 suggestion_changed`; `409 suggestion_not_ready`; `409 suggestion_flagged`; `409 safety_review_mismatch`; `409 request_not_open`; `409 request_changed`.
- `409 active_booking_conflict` when the request has an active booking and the approved category is not `cooling_space`, under the same rule as `PATCH /api/requests/{id}`. Nothing changes.
- The decision, staff user and time are saved on the suggestion (`reviewed_by`, `reviewed_at`). The change to the request is audited as `request.updated` (only when category or priority change) and the decision as `suggestion.approved`, in the same transaction. The `safety_review` is checked but not stored. The support option staff act on afterwards is `staff_values.support_option` where set, otherwise the AI's; both stay on the suggestion.

### Booking after approval

If the approved category is `cooling_space` and the resident needs a place, staff book it as a separate step through the existing `POST /api/bookings`, under its normal rules and permission (`bookings:write`). The interface may offer this as the next step after approval, but it is a second call.

If the booking fails (for example `409 centre_full` or `409 centre_closed`), the approval stands: the request keeps the approved values, the suggestion stays `approved`, and no booking exists. Staff see the booking API's error and can choose another centre or handle the resident manually. The approval is not undone. This is the behaviour evaluation case E03 (stale booking suggestion) checks.

This is how US08b items 6 and 7 are met: the booking goes through Mateusz's booking API and its validation rules, and a closed, full or unavailable centre returns that API's own clear error.

## POST /api/ai/suggestions/{id}/reject

Body: `{"reason": "Resident already has a booking.", "expected_edited_at": null}`. The reason is required, trimmed, 1–500 characters.

- `200` with the suggestion object (`status: "rejected"`, `rejection_reason`, `reviewed_by`, `reviewed_at`). The request is not changed.
- `400` missing or invalid reason; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`; `409 suggestion_changed`.
- The decision, staff user and time are saved on the suggestion and audited as `suggestion.rejected`, without the reason text.
- Rejecting is also how staff leave an outdated suggestion: when approval returns `409 request_changed`, they reject it and ask for a new one, so the one-pending rule never leaves them stuck.

## Manual work without the AI

Staff can always manage requests and bookings without the AI, through `PATCH /api/requests/{id}` and `POST /api/bookings`, which do not depend on it (US08b item 8). When the AI is unavailable (`503 ai_unavailable`) or a suggestion is rejected, nothing blocks the manual workflow.

## Stale or closed requests

Only approval checks the request. Editing (`PATCH`) and rejecting a pending suggestion are allowed even when the request has changed since the AI assessed it or is no longer `open` or `in_progress`, because neither changes the request. Approval is refused in those cases (`409 request_not_open` or `409 request_changed`, step 4). Rejection must stay allowed, because it is how staff close an outdated suggestion and ask for a new one. Each case is tested: rejecting after a change to the request (`test_a_stale_suggestion_can_be_rejected_and_asked_for_again`), editing after a change (`test_a_stale_suggestion_can_still_be_edited`), and editing or rejecting on a closed request (`test_a_suggestion_for_a_closed_request_can_be_edited_and_rejected`).

## Known limitations

- `edited_by` and `edited_at` keep only the last edit: after staff B edits a suggestion that staff A edited before, only B is recorded on it. The AI's original values and the final values are always kept. Accepted for now.
- So there is no permanent record of an edit to the support option alone. An event that records only which fields changed (for example `["support_option"]`, never the text) could be considered separately; it would need a reviewed change to the audit schema, agreed with Mateusz, and rollback tests. This document leaves the audit allowlist as it is.

## Follow-up

- Done in #37: the server refuses a staff support option that copies a flagged AI support option (step 3), with tests. Raised in Mateusz's review of PR #23 and in the description of PR #29 (Jude).

## Design history

- 25 Nov 2026: design agreed with Jude for US08c.
- 26 Nov 2026: approval never creates a booking (option B, proposed by Mateusz).
- 26 Nov 2026, after Mateusz's review: decisions name the version staff saw (`expected_edited_at`), and a flagged suggestion needs a staff support option.
- 26 Nov 2026, after Jude's review on PR #27: a flagged suggestion also needs a matching `safety_review`, and contact details in the AI's text are hidden in responses.
- 27 Nov 2026, #37: a copy of the AI's flagged support option no longer counts as a staff support option.
- Some details were first proposed by André without discussion with Jude, then implemented in PR #24 or PR #25 and approved in their reviews: `staff_values` going back to `null`, `created_by`, `error.existing_suggestion_id`, `404 request_not_found` for a soft-deleted request, `null` clearing a staff value, the code `suggestion_not_ready`, and approval not changing the request's status.
