# AI suggestion review — US08b API contract (draft)

Status: draft, based on the design agreed with Jude on 25 Nov 2026 for US08c, updated on 26 Nov 2026 to the team decision that approval never creates a booking (option B, proposed by Mateusz), and again on 26 Nov after Mateusz's review: decisions name the version staff saw, and a flagged suggestion is never approved unchanged. Implemented in PR #25 (US08b part 2) and PR #27 (US10b). Points marked **(added)** were not discussed with Jude; they are proposals for him to check. US08b is being implemented against this file. When each operation is implemented, it moves into `docs/openapi.json` and `docs/api.md`; until then this file is the reference, because the contract test only accepts documented operations that exist.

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
- `staff_values`: `null` until someone edits; then `{"category": ..., "priority": ..., "support_option": ...}`, where a field that was not edited is `null`. If staff clear every edited field, `staff_values` goes back to `null` **(added)**.
- `edited_at` is also the suggestion's version: every edit gives a strictly later value, and edit, approve and reject must send it back as `expected_edited_at` (see below).
- `safety_flags` (US10b) lists `medical_advice` and/or `approval_claim` found in the AI's own text; empty when none.
- Email addresses and phone-number-like digits in the AI's text are shown as `[email removed]` or `[phone number removed]` (US10b); the stored text is kept.
- `edited_by` and `reviewed_by` are staff user IDs, as in duplicate reviews. `created_by` (the staff user who generated the suggestion) is **(added)**.
- `request_updated_at` is the request's `updated_at` when the AI assessed it. Approval is refused if the request has changed since then (see below).
- There is no `booking_id`: a suggestion never creates or records a booking.
- Text written by staff (`staff_values.support_option`, `rejection_reason`) is never sent to the AI.

## POST /api/ai/suggestions

Body: `{"request_id": 12}` only, as in US08a.

- `201` with the suggestion object and a `Location` header.
- `409 request_not_open` when the request is not `open` or `in_progress`.
- `409 request_changed` when the request was edited (including closed) while the AI was assessing it. Nothing is saved; staff can try again.
- `409 suggestion_already_pending` when the request already has a pending suggestion. Only one pending suggestion per request. The existing ID is returned as `error.existing_suggestion_id` **(added)**: `{"error": {"code": "suggestion_already_pending", "message": "...", "existing_suggestion_id": 7}}`.
- As in US08a: `400` invalid body, `404 request_not_found`, `409 request_description_missing`, `502 ai_invalid_response`, `503 ai_unavailable`. Nothing is saved on any error.

## GET /api/ai/suggestions

Query: `request_id` (optional), `status` (optional: `pending`, `approved`, `rejected`).

- `200` with `{"count": 2, "results": [...]}`, newest first. Without `status`, approved and rejected suggestions are included, so the request page can show the review history.
- `400` for an unknown, repeated or invalid query parameter.
- Suggestions of a soft-deleted request are not listed. Reading, editing, approving or rejecting one returns `404 request_not_found` **(added)**.

## GET /api/ai/suggestions/{id}

- `200` with the suggestion object; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted.

## Version check for edit, approve and reject

Every body includes `expected_edited_at`: the suggestion's `edited_at` exactly as staff saw it, or `null` if it had never been edited. If someone has edited the suggestion since, nothing is saved and `409 suggestion_changed` is returned; staff reload it and decide on the current values. A missing or non-text value is `400`. This follows the same idea as `expected_request_updated_at` in duplicate reviews.

## PATCH /api/ai/suggestions/{id}

Body: `expected_edited_at` and a non-empty subset of `{"category", "priority", "support_option"}`. Values use the same rules as AI output (category and priority from the request API's lists; support option 1–200 characters). `null` clears that staff value, so the AI's value applies again **(added)**.

- `200` with the full updated suggestion object; `edited_by` and `edited_at` are set.
- `400` invalid body or unknown field; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`; `409 suggestion_changed`.
- Audited as `suggestion.edited` when the category or priority staff would approve changes. An edit of the support option alone is kept in `edited_by`/`edited_at` but not in the audit log, because free text is never copied there and the audit writer refuses an unchanged before/after; how to record it is an open question for Mateusz (below).

## POST /api/ai/suggestions/{id}/approve

Body: `{"expected_edited_at": ...}`, plus `"safety_review": {"category": ..., "priority": ...}` for a flagged suggestion (step 3), and nothing else. Approval never creates a booking.

1. For category and priority, the staff value is used where there is one, otherwise the AI's value, field by field.
2. If either is still `null`, approval is refused with a `409`. The code name `suggestion_not_ready` is **(added)**.
3. If the suggestion has `safety_flags`, approval is refused with `409 suggestion_flagged` (US10b) until staff have written their own support option **and** the body has a `safety_review` naming the category and priority from step 1; `error.fields` says which is missing. A `safety_review`, when sent, must equal those values, otherwise `409 safety_review_mismatch`. A flagged suggestion is never approved unchanged, and the approver confirms exactly what changes on the request (Jude's review on PR #27).
4. Approval is refused with `409 request_not_open` if the request is no longer `open` or `in_progress`, and otherwise with `409 request_changed` if the request's `updated_at` is no longer the suggestion's `request_updated_at`. Both checks run inside the write transaction, in that order.
5. The request's category and priority are updated and the suggestion is marked approved, in one transaction. The request's status is not changed **(added)**.

- `200` with the suggestion object (`status: "approved"`, `reviewed_by`, `reviewed_at`).
- `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`; `409 suggestion_changed`; `409 suggestion_not_ready`; `409 suggestion_flagged`; `409 safety_review_mismatch`; `409 request_not_open`; `409 request_changed`.
- `409 active_booking_conflict` when the request has an active booking and the approved category is not `cooling_space`, under the same rule as `PATCH /api/requests/{id}`. Nothing changes.
- The decision, staff user and time are saved on the suggestion (`reviewed_by`, `reviewed_at`). The change to the request is audited as `request.updated` (only when category or priority change) and the decision as `suggestion.approved`, in the same transaction. The support option staff act on afterwards is `staff_values.support_option` where set, otherwise the AI's; both stay on the suggestion.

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

## Known limitation

`edited_by` and `edited_at` keep only the last edit: after staff B edits a suggestion that staff A edited before, only B is recorded on it. The AI's original values and the final values are always kept. Accepted for now.

## Open questions

- Should editing (`PATCH`) also be refused when the request has changed or is no longer open, or only approval? Currently only approval checks this.
- Audit for an edit of the support option alone (question for Mateusz): could `suggestion.edited` accept a privacy-safe `changed_fields` list such as `["support_option"]`? That needs a change to the audit service, so it is not done without his agreement.
