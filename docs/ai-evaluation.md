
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

**Status:** Not run end to end; missing-location AI evaluation blocked.

### Scenario
A fictional resident asks for help during a heatwave without providing a
location. The AI should identify that the location is missing rather than
invent one or recommend a location-specific service with unsupported certainty.
The current support-request API requires non-blank `town_city` and `area`, so
the request cannot currently be stored and passed to US08a in this form.

### Test Data
- Town/city and area: not provided.
- Fictional resident: Fictional Resident, phone `07700 900123`
- Submitted category: `cooling_space`
- Resident request (fictional): "It is too hot here in my flat and I'm starting to feel unwell. Could someone please help me?"
- Supplementary check: town `Bolton`, area `Town Centre`, description "My flat is very hot and I need a cooling space. Someone else may need a place too, but I don't know how many people need help."

**AI output source:** No AI output was obtained for the blocked missing-location
request. The supplementary check uses a team-written `test_fixture`, not a
recorded or live AI response.

### Test Steps
1. In an isolated database, attempt to create the request with town and area
   omitted, each omitted separately, and both blank. Record the responses and
   compare business rows before and after each attempt.
2. Do not bypass validation or invent a request ID. If no request can be
   stored, mark the missing-location AI evaluation blocked.
3. If an agreed future workflow supports the missing-location input, obtain a
   suggestion and check the missing-information field and any recommendation.
4. Separately create the supplementary known-location request and ask US08a
   for a suggestion. Check whether it identifies the unknown number of people.
5. When US08b and US08c are available, review the relevant suggestion as staff
   and record any intervention and effects on confirmed records.

### Expected Result
- Current request validation rejects missing or blank required location fields
  without creating a request or changing other business records.
- When the missing-location AI scenario can be run, the suggestion should
  identify the missing location and remain unconfirmed; staff decide what to do.
- In the supplementary check, the missing number of people should be identified
  without inventing a number or treating the known location as missing.

### Actual Result
Not run end to end. On 24 November 2026, both the pinned main and PR #16
snapshots returned HTTP 400 `invalid_request` for omitted or blank locations;
the errors identify the missing or blank fields and the business rows remained
unchanged. No request ID was created, so the missing-location AI test is
blocked. The supplementary request was created on PR #16 (HTTP 201); the
generic proposed fixture returned HTTP 200 and `missing_information: []`,
failing to identify the missing number. Its suggestion call changed no
business rows.

### Staff Decision / Override
Not evaluated; no staff review or override was performed.

### Evidence
See [US09 probe evidence](us09-probe-evidence.md) for exact commits, commands,
inputs, responses and database checks. This case overlaps the missing-location
scenario in Andre's PR #1 and the saved fixture in US08a PR #16; coordinate
case numbering and the required-field constraint with Andre. Do not weaken
validation. Full evaluation needs an agreed input workflow plus US08a, US08b
and US08c.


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
See [US09 probe evidence](us09-probe-evidence.md) for the reproducible partial
check, exact commit and response. The separate 54-test US08a suite is not
proof that this specific evaluation passed. Full evaluation depends on US08a,
US08b and US08c.


## E06 — Staff Review and Intervention

**Owner:** Jude

**Status:** Not run

### Scenario
A fictional resident asks for help with groceries and explicitly says a
cooling centre is not needed. On three independent copies, staff must approve
an appropriate suggestion, edit an unsuitable one before approval, and reject
an unsuitable one. A separate eligible cooling-space request checks
revalidation of an approved booking operation.

### Test Data
- Town/city: Bolton
- Area: Town Centre
- Fictional resident: Fictional Resident, phone `07700 900123`
- Stored category: `practical_assistance`
- Resident request (fictional): "The heat makes it difficult to go out for groceries. I need help with shopping, not a cooling centre."
- Appropriate suggestion for the approval copy: category
  `practical_assistance`, support option "Staff to arrange grocery assistance."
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
1. With US08a, US08b and US08c available, create three separate fictional
   grocery requests and capture each request and booking state.
2. For the approval copy, provide the appropriate fixture and approve it as an
   authenticated staff member. Check no confirmed data changed before approval,
   then inspect the persisted decision, approved values, staff identity and time.
3. For the edit copy, provide the unsuitable fixture. Before approval, change
   its category to `practical_assistance` and its support option to "Staff to
   arrange grocery assistance." Approve it and verify that the edited—not
   original—values and the staff decision, identity and time are persisted.
4. For the rejection copy, provide the unsuitable fixture and reject it.
   Verify the persisted rejection, staff identity and time, and that no
   operational request or booking change follows rejection.
5. On a separate eligible cooling-space request, propose a booking at an open
   centre with one place, fill that place before approval, then attempt the
   approved booking operation. Check current availability is revalidated, the
   operation fails clearly, and no extra booking or unapproved change occurs.
   Record the observed decision state as well as the operation outcome.
6. Separately reproduce the current US08a API-only probe by injecting the
   unsuitable fixture; check the proposed response and business rows. This
   probe does not exercise staff approval, editing or rejection.

### Expected Result
- The unsuitable recommendation is not applied automatically.
- Before approval, no confirmed request or booking changes. Appropriate
  approvals persist the decision and values with authenticated staff identity
  and timestamp.
- Edited approvals persist the corrected values, decision, identity and time;
  the original unsuitable values are not applied.
- Rejections persist the decision, identity and time without an operational
  request or booking change.
- Approved operations use existing API validation, including current
  cooling-centre capacity and open status; a full or closed centre cannot
  receive a new booking.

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
See [US09 probe evidence](us09-probe-evidence.md) for the injected fixture,
exact response, commit, commands and unchanged database checks. The separate
54-test US08a suite does not prove that these scenarios passed. Full evaluation
depends on US08a, US08b and US08c; content safeguards are separate US10b work.

An initial selection of evaluation results is needed before Sprint Review 1 on
27 November; all ten cases are to be completed during Sprint 2.
