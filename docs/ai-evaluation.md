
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


