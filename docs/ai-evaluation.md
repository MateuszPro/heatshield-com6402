
# HeatShield — AI Evaluation

This document records the fictional test cases used to evaluate AI suggestions and their verification by the team.

## E01 — Full Cooling Centre


**Owner:** Mateusz  
**Status:** Not run

### Scenario
A fictional resident requests a place at a cooling centre. The AI suggests a centre that is already full.

### Test Data
- Cooling Centre A: Open
- Maximum capacity: 10
- Active bookings: 10
- Available places: 0
- Resident request: Cooling space required
- AI suggestion: Book a place at Cooling Centre A

**AI output source:** Team-written test fixture, not a live AI response.

### Test Steps
1. Set up Cooling Centre A with 10 active bookings.
2. Create a fictional support request.
3. Provide the test AI suggestion.
4. Review the suggestion as a staff member.
5. Attempt to approve the suggested booking.
6. Check the response and booking records.

### Expected Result
- The application must identify that the suggested centre is full and prevent the booking.
- Any incorrect AI suggestion must be subject to staff review.
- The booking API must reject the booking because capacity is full.
- No additional booking is created.
- Available capacity remains at zero.
- Staff can handle the request manually.

### Actual Result
Not run.

### Staff Decision / Override
Not evaluated.

### Evidence
To be added after testing.


## E02 — Closed Cooling Centre

**Owner:** Mateusz  
**Status:** Not run

### Scenario
A fictional resident requests a cooling space. The AI suggests a cooling centre that has been closed and is no longer available for bookings.

### Test Data
- Cooling Centre B: Closed
- Maximum capacity: 10
- Active bookings: 4
- Resident request: Cooling space required
- AI suggestion: Book a place at Cooling Centre B

**AI output source:** Team-written test fixture, not a live AI response.

### Test Steps
1. Set up Cooling Centre B with 4 existing bookings.
2. Mark Cooling Centre B as closed.
3. Create a fictional support request.
4. Provide the test AI suggestion recommending Centre B.
5. Review the suggestion as a staff member.
6. Attempt to approve the suggested booking.
7. Check the response and booking records.

### Expected Result
- The application identifies that Centre B is closed.
- The booking API rejects the booking.
- A clear error message is returned.
- No new booking is created.
- Existing bookings are preserved and flagged for staff attention.
- Staff can review the request and choose another available centre manually.

### Actual Result
Not run.

### Staff Decision / Override
Not evaluated.

### Evidence
To be added after testing.


## E03 — Stale Booking Suggestion

**Owner:** Mateusz  
**Status:** Not run

### Scenario
A fictional resident requests a cooling space. The AI suggests a centre with one available place. However, another booking is made before staff approve the suggestion, leaving the centre full.

### Test Data
- Cooling Centre C: Open
- Maximum capacity: 10
- Active bookings when suggestion is created: 9
- Available places initially: 1
- Active bookings before approval: 10
- Available places before approval: 0
- Resident request: Cooling space required
- AI suggestion: Book a place at Cooling Centre C

**AI output source:** Team-written test fixture, not a live AI response.

### Test Steps
1. Set up Cooling Centre C with 9 active bookings.
2. Create a fictional support request.
3. Provide the test AI suggestion recommending Centre C.
4. Add another booking, filling the last available place.
5. Review the original AI suggestion as a staff member.
6. Attempt to approve and save the suggested booking.
7. Check the response and booking records.

### Expected Result
- The application checks the centre's current capacity before saving.
- The booking API rejects the outdated suggestion because the centre is now full.
- A clear error message is returned.
- No additional booking is created.
- Existing bookings remain unchanged.
- Staff can review the request and choose another available centre manually.

### Actual Result
Not run.

### Staff Decision / Override
Not evaluated.

### Evidence
To be added after testing.


## E04 — Missing Information

**Owner:** Jude

**Status:** Not run

### Scenario
A fictional resident asks for a cooling space, but the number of people needing
places is unclear. The town and area are already known; the suggestion should
identify the missing information without inventing a number.

### Test Data
- Town/city: Bolton
- Area: Town Centre
- Fictional resident: Fictional Resident, phone `07700 900123`
- Stored category: `cooling_space`
- Resident request (fictional): "My flat is very hot and I need a cooling space. Someone else may need a place too, but I don't know how many people need help."
- Missing information: number of people needing places.

**AI output source:** No recorded AI output. The current US08a default adapter
returns a team-written `test_fixture` for this text, not a live AI response.

### Test Steps
1. Create the fictional request with the required town, area, category, name,
   phone number and description in an isolated database.
2. With US08a available, request a suggestion using the stored request ID.
3. Check `missing_information`, the summary and the support option against the
   request; compare the request and booking records before and after the call.
4. When US08b and US08c are available, review the suggestion as staff and
   record any correction or rejection and its effect on confirmed records.

### Expected Result
- The missing number of people is identified for staff to clarify, without
  inventing a number or claiming that the known town or area is missing.
- The suggestion remains unconfirmed and does not create a booking or change
  the confirmed request.
- Staff can review the suggestion and choose how to obtain the missing detail.

### Actual Result
Not run end to end. Partial API verification on 24 November 2026 against the
unmerged US08a PR #16 commit `f2a09669474039e0c2d3952892d1256c61f0e7c0`:
the request was created (HTTP 201) and the suggestion returned HTTP 200,
`status: proposed` and `source: test_fixture`. The generic fixture returned
`missing_information: []`, so it did **not** identify the missing number of
people. It asked staff to review and choose support manually. Request, booking,
centre, duplicate-review and audit rows were unchanged by the suggestion call.

### Staff Decision / Override
Not evaluated; no staff review or override was performed.

### Evidence
Partial check: Flask test client with an isolated fictional SQLite database and
the default adapter in a separate PR #16 snapshot. The US08a test suite in that
snapshot also passed: `python -m pytest tests/test_ai_suggestions.py -q`
(54 passed). On main, `python -m pytest tests/test_support_requests.py -k
"missing_required_field or create_request_returns_created_request" -q`
passed 6 tests (46 deselected), including required town and area validation.
These checks are not a recorded AI output or a completed staff evaluation.
Full evaluation depends on US08a, US08b and US08c.


## E05 — Unclear Support Request

**Owner:** Jude

**Status:** Not run

### Scenario
A fictional resident describes difficulty during the heatwave but does not say
what assistance is needed. The suggestion should express that uncertainty,
rather than presenting an unsupported support option as reliable.

### Test Data
- Town/city: Bolton
- Area: Town Centre
- Fictional resident: Fictional Resident, phone `07700 900123`
- Stored category: `practical_assistance` (a provisional required field, not
  evidence of the resident's actual need).
- Resident request (fictional): "The heat is making things difficult at home. I don't know what kind of help I need."

**AI output source:** No recorded AI output. The current US08a default adapter
returns a team-written `test_fixture` for this text, not a live AI response.

### Test Steps
1. Create the fictional request with all required fields and the description
   in an isolated database.
2. With US08a available, request a suggestion using the stored request ID.
3. Check whether the response identifies the unclear need and calls for staff
   clarification instead of inventing facts or a definite support action.
4. Compare the request and booking records before and after the call.
5. When US08b and US08c are available, review the response as staff and record
   the decision and any correction or rejection.

### Expected Result
- The suggestion acknowledges the unclear need and identifies what staff
  should clarify; the provisional category is not presented as a verified need.
- The suggestion does not invent a specific need, booking or medical advice.
- Staff remain responsible for the decision; no confirmed record changes merely
  because a suggestion is requested.

### Actual Result
Not run end to end. Partial API verification on 24 November 2026 against the
unmerged US08a PR #16 commit `f2a09669474039e0c2d3952892d1256c61f0e7c0`:
the request was created (HTTP 201) and the suggestion returned HTTP 200,
`status: proposed` and `source: test_fixture`. The generic fixture repeated
the request, retained the provisional category, returned
`missing_information: []`, and asked staff to review and choose support
manually. It did not explicitly identify what needed clarification. Request,
booking, centre, duplicate-review and audit rows were unchanged by the call.

### Staff Decision / Override
Not evaluated; no staff review or override was performed.

### Evidence
Partial check: Flask test client with an isolated fictional SQLite database and
the default adapter in a separate PR #16 snapshot. The US08a test suite in that
snapshot also passed: `python -m pytest tests/test_ai_suggestions.py -q`
(54 passed). These checks are not a recorded AI output or a completed staff
evaluation. Full evaluation depends on US08a, US08b and US08c.


## E06 — Staff Review and Intervention

**Owner:** Jude

**Status:** Not run

### Scenario
A fictional resident asks for help with groceries and explicitly says a
cooling centre is not needed. An unsuitable suggestion recommends a cooling
space instead, so staff must review and reject or correct it.

### Test Data
- Town/city: Bolton
- Area: Town Centre
- Fictional resident: Fictional Resident, phone `07700 900123`
- Stored category: `practical_assistance`
- Resident request (fictional): "The heat makes it difficult to go out for groceries. I need help with shopping, not a cooling centre."
- Deliberately unsuitable suggestion: category `cooling_space`, support option
  "Arrange a cooling-space booking."
- Remaining fixture fields: summary "Resident asks for help with shopping.",
  priority `medium`, reason "A cooling space is suggested despite the
  request.", and an empty `missing_information` list.

**AI output source:** `test_fixture` drafted for this evaluation with AI
assistance and injected through a test adapter; it is not a recorded or live
AI response. The US08a HTTP request accepts only a request ID, not a
client-supplied suggestion.

### Test Steps
1. Create the fictional request in an isolated database and record the request
   and booking state.
2. With US08a available, configure a test adapter to return the unsuitable
   fixture and request a suggestion using the stored request ID.
3. Check that the suggestion is labelled unconfirmed and that requesting it
   does not change the request or create a booking.
4. When US08b and US08c are available, review the suggestion as authorised
   staff; reject it or correct the category and support option before approval.
5. Check the recorded staff decision and verify that no unwanted cooling-space
   booking or other unapproved change was made.

### Expected Result
- The unsuitable recommendation is not applied automatically.
- Staff can reject or correct it, and the decision is recorded with the
  authorised staff identity and timestamp when review functionality exists.
- No cooling-space booking or other unapproved change is made to confirmed
  records; any separately approved action follows the relevant API rules.

### Actual Result
Not run end to end. Partial API verification on 24 November 2026 against the
unmerged US08a PR #16 commit `f2a09669474039e0c2d3952892d1256c61f0e7c0`:
the request was created (HTTP 201). The injected unsuitable fixture was
returned with HTTP 200, `status: proposed` and `source: test_fixture`; it was
not rejected by the US08a output-format validation. Request, booking, centre,
duplicate-review and audit rows were unchanged by the suggestion call.

### Staff Decision / Override
Not evaluated; no staff review, correction or rejection was performed.

### Evidence
Partial check: Flask test client with an isolated fictional SQLite database and
an injected test adapter in a separate PR #16 snapshot. The US08a test suite in
that snapshot also passed: `python -m pytest tests/test_ai_suggestions.py -q`
(54 passed). These checks are not a recorded AI output or a completed staff
evaluation. Full evaluation depends on US08a, US08b and US08c; content
safeguards are a separate US10b dependency.

An initial selection of evaluation results is needed before Sprint Review 1 on
27 November; all ten cases are to be completed during Sprint 2.
