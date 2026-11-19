# HeatShield — API Integration Contract

**Version:** 0.1 (initial design)  
**Owner:** Mateusz  
**Module:** COM6402 Agile Programming  
**Status:** Proposed contract for team review. Not yet implemented or tested.

This document defines the interfaces Mateusz provides to Jude's Django UI and Andre's AI approval workflow. It does not assign ownership of Jude's or Andre's features.

## 1. Architecture and ownership

- **Django (Jude):** Staff-facing interface, support request pages, booking forms and dashboard.
- **Flask API (shared codebase):** Jude builds the support request API, Mateusz builds booking and related operations, and Andre builds AI suggestion/approval operations.
- **SQLite:** Flask-owned application data for support requests, centres, bookings and audit records.
- **Integration:** Django communicates with Flask via HTTP and JSON. Django must not write booking records directly.
- **Authentication:** Django's built-in staff authentication, with signed, short-lived tokens for server-to-server calls to Flask. Exact claims, token signing and account-setup ownership need team confirmation.

**Local API base URL (proposed):** http://127.0.0.1:5000/api

## 2. Mateusz's API endpoints

| Method | Path | Purpose | Story |
| --- | --- | --- | --- |
| GET | /api/health | Flask health check | US04c |
| GET | /api/centres | Centre capacity, open status and availability | US04c |
| GET | /api/bookings | List bookings and filter by request or centre | US04c |
| GET | /api/bookings/{id} | Retrieve one booking | US04c |
| POST | /api/bookings | Create an authorised booking | US04c/US04d |
| PATCH | /api/bookings/{id} | Update status, including cancellation | US04c |
| POST | /api/centres/{id}/close | Close a centre and flag affected bookings | US04e |
| POST | /api/bookings/{id}/reassign | Move an existing booking to a new centre | US04f |
| GET | /api/requests/{id}/duplicate-candidates | Suggest possible duplicate requests | US11 |
| POST | /api/requests/{id}/duplicate-reviews | Record an authorised staff review | US11 |
| GET | /api/reports/summary?format=json | Aggregated operational statistics as JSON | US15 |
| GET | /api/reports/summary?format=csv | Aggregated operational statistics as CSV | US15 |

The closure and reassignment contract must be checked against Francis's detailed change request before implementation. Some features are optional enhancements and may not be completed in the first increment.

## 3. Support request fields required from Jude

A booking references an existing support request through its integer **request_id**. The support request has an integer primary key **id**.

For duplicate detection we propose these support request fields:

| Field | Meaning |
| --- | --- |
| id | Unique support request ID |
| resident_name | Resident's full name |
| phone_number | Contact telephone number |
| town_city | Town or city |
| category | Assistance category (including cooling_space) |

Jude owns the rest of his request model and API, including status, priority and filtering. The extra resident fields are a proposed integration requirement and should be reflected in Jude's form/model after review. The booking table does **not** duplicate these personal details.

**Privacy:** Use fictional residents in tests and demonstrations. Restrict access to personal details; do not put them in audit details, AI inputs unless necessary and agreed, or anonymous exports.

## 4. Centre availability — GET /api/centres

Example response (HTTP 200):

    [
      {
        "id": 1,
        "name": "Cooling Centre A",
        "capacity": 10,
        "is_open": true,
        "available_places": 3
      }
    ]

Return an empty JSON array when no centres exist.

For open centres: available_places = max(0, capacity - number of active bookings). Closed centres show zero bookable places. Availability is calculated from persistent records, not stored as a separate editable counter.

Jude may display this value, but **Flask must validate capacity again when saving a booking**.

## 5. Create booking — POST /api/bookings

Request:

    {
      "request_id": 12,
      "centre_id": 1
    }

Successful example response (HTTP 201 Created, Location: /api/bookings/25):

    {
      "id": 25,
      "request_id": 12,
      "centre_id": 1,
      "status": "active",
      "needs_reassignment": false,
      "created_at": "2026-11-23T10:30:00Z",
      "updated_at": "2026-11-23T10:30:00Z"
    }

**Rules:**
- One active booking reserves one place for the single simulated heatwave session.
- The linked support request must exist and be for cooling_space assistance.
- The destination centre must exist, be open, and have free capacity.
- A support request can have at most one active booking.
- Client input never determines the authenticated staff identity.
- A shared BookingService performs business validation for both manual and staff-approved AI bookings.
- Check capacity inside a SQLite write transaction (planned BEGIN IMMEDIATE); use rollback for any failure. Test simultaneous competing bookings rather than assuming transactions alone prevent races.
- Record successful changes with a shared audit mechanism within the same transaction.

## 6. View, update and filter bookings

- GET /api/bookings — list bookings. Proposed optional query parameters: request_id, centre_id and needs_reassignment (true/false).
- GET /api/bookings/{id} — retrieve one booking.
- PATCH /api/bookings/{id} — status updates, initially cancellation using:

      {"status": "cancelled"}

Cancellation releases capacity while preserving booking history. Moving a booking between centres uses the dedicated reassignment operation, not PATCH.

## 7. Errors and access control

Standard error JSON:

    {
      "error": {
        "code": "centre_full",
        "message": "No places are available at this centre."
      }
    }

| HTTP | Example |
| --- | --- |
| 400 | Missing or invalid request fields |
| 401 | Missing, invalid or expired credentials |
| 403 | Authenticated staff member lacks permission |
| 404 | Referenced support request, centre or booking does not exist |
| 409 | Centre full/closed; duplicate active booking; invalid reassignment |
| 500 | Unexpected server-side error (without exposing sensitive details) |

All mutation endpoints require authorised staff. Health checking may remain public. Other read endpoints require staff access under the agreed permissions policy. On failure, records and centre capacity must remain unchanged, with no misleading success audit event.

## 8. Authentication integration (D06)

**Proposed flow:**
1. Staff sign in using Django's built-in authentication.
2. Django makes a server-side Flask request with a short-lived signed Bearer token.
3. Flask verifies signature, expiry, audience and permissions before modifying business data.
4. Audit events use the verified staff identity, never a supplied staff_id field.

Django Admin can create fictional staff accounts; a public registration page is not required.

Mateusz has offered to set up the shared Django authentication foundation and Flask verification to reduce Jude's workload. **The team must confirm this ownership split.** Jude protects his Django pages; Andre protects AI approval operations. Do not share signing secrets through the browser or commit them to GitHub.

## 9. Audit mechanism (D07)

Mateusz will implement a shared Flask audit function and SQLite audit_logs table. Each event will contain:

- action (e.g. booking.created, booking.cancelled, booking.reassigned, centre.closed)
- entity_type and entity_id
- verified staff_user_id
- server-generated UTC created_at
- relevant non-sensitive details (for example, the previous/new centre IDs)

Audit records are append-only through normal application operations. Save the business change and its audit event atomically. Jude can call the same function for support request status changes; Andre can call it for AI approval/rejection events.

## 10. Centre closure and reassignment (D08/D09)

**POST /api/centres/{id}/close:** Require authorised staff, close an existing centre, flag affected active bookings with needs_reassignment=true, preserve booking records, prevent new bookings and audit the action. Repeated closure should not create duplicate success audit events.

**GET /api/bookings?needs_reassignment=true:** Provide affected bookings to Jude's interface.

**POST /api/bookings/{id}/reassign** request:

    {"new_centre_id": 2}

Validate that the existing booking is eligible and active, and the destination centre is open with free capacity. Update the **existing** booking ID, clear the reassignment flag, recalculate availability and audit old/new centre IDs, all within one transaction. Failed reassignments leave the original booking unchanged.

**Important:** Final behaviour is provisional until the detailed Product Owner centre-closure change request is reviewed. Automatic reassignment is out of scope.

## 11. Duplicate detection (D10)

Mateusz will use Jude's existing support request data to flag **possible** duplicate requests by comparing normalised resident names, phone numbers and town/city, together with request category and relevant status.

- Do not assume matching contact information proves duplication.
- Staff can accept or reject suggested matches; no requests are automatically merged or deleted.
- A single support request cannot have two active cooling-space bookings.
- A possible match across distinct requests triggers a staff review; it should not silently delete data or automatically reject a legitimate repeat request.
- Matching rules, false positives and missed matches must be documented and tested.

Proposed review request:

    POST /api/requests/12/duplicate-reviews
    {"candidate_request_id": 18, "decision": "rejected"}

The exact matching thresholds and review response schema will be finalised when Jude's fields are available.

## 12. Export and reporting (D12)

GET /api/reports/summary accepts format=json or format=csv, returning **aggregated** request and booking counts. Use database aggregation and enforce staff authorisation.

Do not export resident names, telephone numbers, descriptions or other identifying details. Handle empty datasets and invalid format values. Detailed fields and example output will be finalised during implementation.

## 13. AI approval integration — Andre

Andre owns AI suggestions and staff approval. AI suggestions **cannot confirm bookings without human approval**.

When authorised staff approve an AI suggestion requiring a booking, Andre's workflow must call Mateusz's validated booking operation or the same BookingService. Andre must not write bookings directly or implement a different capacity rule. The same full/closed-centre and authorisation checks apply.

Andre may use the shared audit function for approval and rejection decisions.

## 14. Testing, reviews and CI (D11/D13)

- Use pytest with isolated SQLite test data for repeatable unit/API tests.
- Verify successful creation, cancellation, capacity, validation errors, permissions, rollback and audit consistency.
- Include a concurrent booking test using **separate SQLite connections** to prove the last place cannot be allocated twice.
- Jude tests Django-to-Flask integration and user-facing errors; Andre tests AI approval integration.
- Mateusz tests his booking, security, audit, centre-closure, reassignment, duplicate-detection and reporting functionality.
- Use feature branches and Pull Requests under docs/collaboration.md; have a teammate review changes.
- Once the essential tests are available, US14 may add a GitHub Actions Pull Request workflow. Tests must not rely on private API credentials.

## 15. Open points for team review

1. Jude: confirm the request ID and proposed resident field names in the support request model/form.
2. Jude and Andre: confirm who will configure Django authentication and the signed-token claims/permissions.
3. Andre: confirm approved AI bookings will pass through the shared booking validation.
4. All: confirm who owns business-database migrations and how the Django and Flask components share the project setup.
5. All: check closure and reassignment against Francis's detailed change request.

**Documentation status:** This is the initial interface agreement, not evidence that endpoints or tests already exist. Update request/response examples and integration details alongside the code as they are implemented.
