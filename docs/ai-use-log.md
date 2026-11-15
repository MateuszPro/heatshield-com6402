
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

**Date and task:** 9 November 2026 — Planning the cooling-space booking system.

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

- [Screenshot 1 — Initial AI recommendation](activity1-initial.png)
- [Screenshot 2 — Concurrency risk and revised AI recommendation](activity1-concurrency.png)
- Trello: US04c — Book Cooling Space and US04d — Validate Cooling-Space Bookings.



## Jude

Entries to be added.

## Andre

Entries to be added.
