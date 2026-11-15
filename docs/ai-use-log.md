
# HeatShield - AI Use Log

This document records how team members used AI during the HeatShield project and how they checked its suggestions.

Each entry should include:
- Date and task
- AI tool used
- How AI was used
- What was checked or questioned
- Final decision and reasoning
- Supporting evidence

## Mateusz

### Activity 1 - Checking the Risk of Overbooking

**Date and task:** 9 November 2026 - Planning the cooling-space booking system.

**AI tool used:** ChatGPT

**How AI was used**

I used ChatGPT to discuss how the booking system should check available spaces before confirming a booking. The suggested approach was to check the centre's capacity and save the booking if there was enough space.

At first, this seemed reasonable because the system would check the number of available places before accepting a booking.

**What I checked or questioned**

I started thinking about what would happen if two staff members tried to book the last available place at almost the same time.

Both requests could see that one place was available before either booking was saved. I was concerned that the system might accept both bookings, even though only one space remained.

I questioned whether the original approach was safe enough. I also wanted to understand how SQLite handles simultaneous requests and whether a simple capacity check would prevent this problem.

**My decision and reasoning**

I decided that checking capacity and saving a booking should be handled together, rather than as two separate operations.

I considered using a database transaction with suitable concurrency protection. I also decided that we should test a situation where two booking requests compete for the final available place.

I have not chosen the final implementation yet because we are still waiting for the lecturer's starter code.

This discussion helped me understand that AI can suggest something that works in a simple situation but might cause problems when several people use the system at once.

**Supporting evidence**


**Supporting evidence**

- [Screenshot 1 - Initial AI recommendation](activity1-initial.png)
- [Screenshot 2 - Concurrency risk and revised AI recommendation](activity1-concurrency.png)
- Trello: US04c — Book Cooling Space and US04d — Validate Cooling-Space Bookings.

### Activity 2 - Checking the Reliability of Audit Logging

**Date and task:** 9 November 2026 - Planning the audit trail for HeatShield.

**AI tool used:** ChatGPT

**How AI was used**

I used ChatGPT to discuss how HeatShield could record booking changes and identify which staff member made them. We looked at how the Flask API could save this information in SQLite.

**What I checked or questioned**

One issue I raised was the risk of saving a booking and its audit record separately.

I pointed out that if the booking was saved successfully but writing the audit record failed, the system would have a changed booking without a record of who changed it.

I questioned whether this approach was reliable enough, especially because the audit trail is supposed to help us track important changes.

I also raised another concern about trusting staff IDs sent from the Django interface. Someone could potentially change the ID in an API request, which might cause the system to record the wrong employee.

**My decision and reasoning**

I concluded that the booking change and its audit record should be saved within the same database transaction. If either operation fails, neither change should be committed.

I also decided that the backend should use the authenticated staff identity instead of trusting an ID supplied by the browser.

I still need to check how these ideas fit the lecturer's starter code before implementing them.

**What I learned**

This showed me that AI can suggest an approach that works in normal situations but may cause problems when something fails. I learned that checking failure scenarios is important, particularly when working with security and audit records.

**Supporting evidence**

- [Screenshot 1 — Initial AI discussion about audit logging](activity2-initial.png)
- [Screenshot 2 — My concerns about failed audit records and staff identity](activity2-security.png)
- Trello: US06a — Staff Access Control and US06b - Audit Trail.

## Jude

Entries to be added.

## Andre

Entries to be added.
