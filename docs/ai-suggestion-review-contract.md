# AI suggestion review — US08b API contract (draft)

Status: draft, based on the design agreed with Jude on 25 Nov 2026 for US08c. Points marked **(added)** were not discussed with Jude; they are proposals for him to check. US08b is being implemented against this file. When each operation is implemented, it moves into `docs/openapi.json` and `docs/api.md`; until then this file is the reference, because the contract test only accepts documented operations that exist.

Builds on US08a (`POST /api/ai/suggestions`, PR #16). Errors use the existing envelope: `{"error": {"code": "...", "message": "..."}}`.

## Endpoints

| Method | Path | Purpose | Permission |
| --- | --- | --- | --- |
| POST | `/api/ai/suggestions` | Generate and save a pending suggestion for one request | `requests:write` |
| GET | `/api/ai/suggestions` | List suggestions (filters: `request_id`, `status`) | `requests:read` |
| GET | `/api/ai/suggestions/{id}` | Read one suggestion | `requests:read` |
| PATCH | `/api/ai/suggestions/{id}` | Staff edit category, priority or support option | `requests:write` |
| POST | `/api/ai/suggestions/{id}/approve` | Approve; apply values to the request, optionally book a centre | `requests:write` (+ `bookings:write` with a centre) |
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
  "booking_id": null
}
```

- `status`: `pending`, `approved` or `rejected`. Approved and rejected are final.
- `category` and `priority` may be `null` (not assessed); `missing_information` then says what staff must find out.
- `staff_values`: `null` until someone edits; then `{"category": ..., "priority": ..., "support_option": ...}`, where a field that was not edited is `null`. If staff clear every edited field, `staff_values` goes back to `null` **(added)**.
- `edited_by` and `reviewed_by` are staff user IDs, as in duplicate reviews. `created_by` (the staff user who generated the suggestion) is **(added)**.
- `booking_id` is set only when approval created a booking.
- Text written by staff (`staff_values.support_option`, `rejection_reason`) is never sent to the AI.

## POST /api/ai/suggestions

Body: `{"request_id": 12}` only, as in US08a.

- `201` with the suggestion object and a `Location` header.
- `409 suggestion_already_pending` when the request already has a pending suggestion. Only one pending suggestion per request. The existing ID is returned as `error.existing_suggestion_id` **(added)**: `{"error": {"code": "suggestion_already_pending", "message": "...", "existing_suggestion_id": 7}}`.
- As in US08a: `400` invalid body, `404 request_not_found`, `409 request_description_missing`, `502 ai_invalid_response`, `503 ai_unavailable`. Nothing is saved on any error.

## GET /api/ai/suggestions

Query: `request_id` (optional), `status` (optional: `pending`, `approved`, `rejected`).

- `200` with `{"count": 2, "results": [...]}`, newest first. Without `status`, approved and rejected suggestions are included, so the request page can show the review history.
- Suggestions of a soft-deleted request are not listed. Reading, editing, approving or rejecting one returns `404 request_not_found` **(added)**.

## GET /api/ai/suggestions/{id}

- `200` with the suggestion object; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted.

## PATCH /api/ai/suggestions/{id}

Body: a non-empty subset of `{"category", "priority", "support_option"}`. Values use the same rules as AI output (category and priority from the request API's lists; support option 1–200 characters). `null` clears that staff value, so the AI's value applies again **(added)**.

- `200` with the full updated suggestion object; `edited_by` and `edited_at` are set.
- `400` invalid body or unknown field; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`.

## POST /api/ai/suggestions/{id}/approve

Body: `{}` or `{"centre_id": 2}`.

1. For category and priority, the staff value is used where there is one, otherwise the AI's value, field by field.
2. If either is still `null`, approval is refused with a `409`. The code name `suggestion_not_ready` is **(added)**.
3. The request's category and priority are updated. The request's status is not changed **(added)**.
4. With `centre_id`, a booking is created through the existing booking service, under its normal rules (the request must now be `cooling_space`, open or in progress, with no active booking; the centre must be open with a free place).
5. Steps 3 and 4 run in one transaction. If the booking fails, nothing changes: the request keeps its values and the suggestion stays pending.

- `200` with the suggestion object (`status: "approved"`, `reviewed_by`, `reviewed_at`, and `booking_id` when a booking was made).
- `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`; `409 suggestion_not_ready`.
- Booking errors as from `POST /api/bookings`: `404 centre_not_found`, `409 centre_closed`, `409 centre_full`, `409 duplicate_active_booking`, `409 request_not_cooling_space`, `409 request_not_bookable` **(added: the exact list, taken from the current OpenAPI contract)**.
- `403` when `centre_id` is sent without `bookings:write`.
- The decision, staff user and time are saved on the suggestion (`reviewed_by`, `reviewed_at`). How the existing audit service records the change to the request, and whether it can include the suggestion ID, is still to be confirmed.

## POST /api/ai/suggestions/{id}/reject

Body: `{"reason": "Resident already has a booking."}`. The reason is required, trimmed, 1–500 characters.

- `200` with the suggestion object (`status: "rejected"`, `rejection_reason`, `reviewed_by`, `reviewed_at`). The request is not changed.
- `400` missing or invalid reason; `404 suggestion_not_found`; `404 request_not_found` if the request was soft-deleted; `409 suggestion_not_pending`.
- The decision, staff user and time are saved on the suggestion. Whether the audit service should also record rejections is still to be confirmed.

## Manual work without the AI

Staff can always manage requests and bookings without the AI, through `PATCH /api/requests/{id}` and `POST /api/bookings`, which do not depend on it (US08b item 8). When the AI is unavailable (`503 ai_unavailable`) or a suggestion is rejected, nothing blocks the manual workflow.

## Known limitation

`edited_by` and `edited_at` keep only the last edit. If two staff users edit the same suggestion, the first one is not kept in the suggestion. The AI's original values and the final values are always kept. Accepted for Sprint 1.

## Open questions

- Stale approvals: should approve take `expected_request_updated_at`, as duplicate reviews do, and return `409` if the request changed since the suggestion was made? This would cover evaluation case E03.
- Approving a suggestion for a request that is already completed or closed: allowed, or refused?
- US10b may add a `safety_flags` list to the suggestion object later. The interface should ignore fields it does not know.
