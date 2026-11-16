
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

- [Screenshot 1 - Initial AI discussion about audit logging](activity2-initial.png)
- [Screenshot 2 - My concerns about failed audit records and staff identity](activity2-security.png)
- Trello: US06a — Staff Access Control and US06b - Audit Trail.

### Activity 3 - Checking AI-Generated Requirements

**Date and task:** 11-15 November 2026 - Reviewing the HeatShield Product Backlog.

**AI tool used:** ChatGPT

**How AI was used**

I used ChatGPT to help improve our Trello backlog after receiving feedback from Francis. It helped me rewrite some User Stories and prepare Definitions of Done for the tasks.

The suggestions looked reasonable at first, but I wanted to make sure they matched what we actually needed to develop.

**What I checked or questioned**

During a further review, ChatGPT identified problems with some of its earlier suggestions.

For example, US07a included creating support requests through Django, even though the task was about viewing requests and updating their status.

Another problem was US07d. AI included booking information in the Definition of Done, although this task was only supposed to provide a basic dashboard showing request numbers.

I questioned whether these extra requirements should be included. Our project has a limited development time, and adding unnecessary features could affect our estimates and make it harder to complete the important tasks.

**My decision and reasoning**

I compared the AI suggestions with the original task descriptions and Acceptance Criteria.

I decided to remove the requirements that went beyond the agreed scope. I corrected both cards manually and checked them again.

I also asked ChatGPT to audit the updated backlog before I considered the preparation work complete.

I think this was important because even small changes to requirements can create additional development and testing work.

**What I learned**

I realised that AI can produce detailed requirements that sound correct but do not always match the original task.

I learned that I should check AI suggestions against the actual requirements instead of accepting them simply because they are clearly written.

**Supporting evidence**

- Trello: US07a - Django Support Request Interface.
- Trello: US07d - Basic Dashboard.
- ChatGPT backlog audit and subsequent corrections.
## Jude

Entries to be added.

## Andre

### Activity 1 - Using Claude to Draft My Trello Cards

**Date and task:** 9 November 2026 - Creating Trello cards for my assigned AI tasks.

**AI tool used:** Claude, connected to Trello

**How AI was used**

I connected Claude to Trello and asked it to create backlog cards from the assessment brief and the Team Working Guide.

**What I checked or questioned**

Claude mixed up two numbering schemes (the brief's user story numbers and the guide's task numbers) and created cards that were not mine. I noticed this, corrected it twice and had the wrong cards archived. Claude also flagged that one story lasted both Sprints, which weakens the "Small" criterion of INVEST.

After this, the team decided to generate all the cards with the same AI so that they would be consistent. Mateusz generated the final cards with ChatGPT. I reviewed them by comparing them with the lecturer's presentations on Moodle (Requirements Engineering, and Backlog Refinement in Agile & INVEST Criteria) to check that they were correct.

**My decision and reasoning**

I agreed to use one set of cards for the whole team, so my own cards were archived and replaced by the cards Mateusz generated.

**What I learned**

AI can mix up numbering and structure when it works from several documents, so I need to check each card against the brief and the lecturer's material instead of trusting it.

**Supporting evidence**

- Trello activity log for 9 November 2026 (my cards and the wrong cards that were archived).
- Lecturer's Moodle presentations: Requirements Engineering; Backlog Refinement in Agile & INVEST Criteria.
- Claude conversation (link to be added).

### Activity 2 - Using AI to Understand the Lecturer's Flask Code

**Date and task:** 16 November 2026 - Preparing to work on the Flask API for my HeatShield backend tasks.

**AI tool used:** Claude

**How AI was used**

I sent Claude the lecturer's pytest test file for a Flask API (from his Teams message) and asked it to explain what each line does.

**What I checked or questioned**

I did not only read the explanation. I wrote the code myself based on what Claude explained and ran it. It worked, which showed me that the explanation was correct.

**My decision and reasoning**

I accepted the explanation as accurate because the code I wrote from it ran correctly.

**What I learned**

Writing and running the code myself was a reliable way to check an AI explanation, instead of trusting it only because it sounded clear.

**Supporting evidence**

- Lecturer's Teams message containing the pytest test file (copy of the code: docs/activity2-lecturer-test-file.md).
- Claude conversation: link not available, because I used Claude on a university computer and can no longer access that conversation.
