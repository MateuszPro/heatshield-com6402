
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

### Activity 1 - Reviewing the Sprint 1 Backlog and Workload

**Date and task:** 16 November 2026 - Preparing the Sprint 1 task selection for the team.

**AI tool used:** OpenAI ChatGPT, connected to Trello

**How AI was used**

I asked ChatGPT to examine the live HeatShield Trello backlog and compare Mateusz's suggested Sprint 1 tasks with the Team Working Guide. It identified dependencies between the Flask request API, cooling-space booking API and Django interface, then suggested including search and selected Django work in Sprint 1.

**What I checked or questioned**

I questioned whether adding more work to a five-day Sprint was realistic, even though we only have two Sprints. I also asked ChatGPT to compare the total number of cards assigned to each team member because the proposed allocation appeared uneven. The discussion distinguished card counts from estimated effort and showed why we still need the team's Story Point estimates.

**My decision and reasoning**

I sent Mateusz and Andre an expanded proposal covering US04a, US04b, US05, US07a and US07c for my own Sprint 1 work, alongside their proposed tasks. I made clear that this was for discussion, not an agreed Sprint commitment. No cards were moved on my behalf, and the team still needs to confirm scope and capacity.

**What I learned**

An AI-generated Sprint plan can be useful for exposing dependencies, but it does not establish how much a team can complete. The estimates and final selection need agreement from all three members.

**Supporting evidence**

- HeatShield Trello: Product Backlog, US04a, US04b, US05, US07a and US07c.
- ChatGPT discussion on 16 November 2026 and my message proposing the revised Sprint 1 scope in the team chat.

### Activity 2 - Reviewing the Risk Register and Proposing R09

**Date and task:** 16 November 2026 - Contributing a Django-related project risk to US01b.

**AI tool used:** OpenAI ChatGPT, connected to GitHub

**How AI was used**

I asked ChatGPT to inspect Andre's Pull Request #1, including the proposed Risk Register, and identify a specific risk related to my Django interface responsibilities. It suggested that a staff member could see a success message when a Flask request update or booking had actually failed.

**What I checked or questioned**

ChatGPT compared the proposed R09 with R03 in the actual Risk Register. R03 concerns general Django/Flask integration, whereas the proposed R09 concerns misleading information shown to staff after a rejected operation. It also checked the references to E01-E03 against the existing `docs/ai-evaluation.md` scenarios and identified where the references did not fully support the risks. This was a documentation review; no application tests were run.

**My decision and reasoning**

I proposed R09 with Medium likelihood and High impact, and a mitigation involving checking API responses, displaying errors and testing failed updates and bookings. I submitted the proposal and review points as a comment on Andre's Pull Request, without approving or merging it. The final risk wording and ratings remain subject to team review.

**What I learned**

A risk should describe a specific failure and how we intend to test or prevent it. References to tests need to match the scenarios those tests actually cover.

**Supporting evidence**

- [Andre's Pull Request #1 and Jude's review comment](https://github.com/MateuszPro/heatshield-com6402/pull/1).
- `docs/risk-register.md` (proposed in PR #1) and `docs/ai-evaluation.md` on the main branch.
- ChatGPT review on 16 November 2026.

## Andre

Entries to be added.
