# HeatShield UI/UX review

Date: 26 November 2026
Reviewer: AI-assisted browser review (OpenCode), checked by Jude
Status: findings presented to Jude; only the approved items below were implemented.

## Purpose and scope

This review covers the staff-facing HeatShield application: staff login,
navigation, dashboard, support-request list/search/filter, request detail and
status changes, request creation, cooling-centre booking and management, AI
suggestions and review, and role-based permissions. It also checks responsive
layout, accessibility, colour contrast, empty/error states and confirmation
messages.

The review was performed by interacting with the running application in a real
browser, not by reading source code alone. It used fictional, isolated data
only. The review covered both currently running previews:

- `http://127.0.0.1:8200` - the Sprint 2 UI redesign branch. It has the modern
  teal/ivory design but not the US08c AI review.
- `http://127.0.0.1:18000` - the US08c clean candidate. It has the full AI
  review but still uses the pre-redesign Bootstrap styling.

The two previews are separate because the redesign and US08c are not yet merged.
That separation is itself recorded as the top finding.

## Overall impression

The Sprint 2 redesign is coherent and professional: the teal/ivory identity is
consistent, the split-screen login is polished, forms validate well, permissions
are correctly gated, and the layout holds at 320-1440px without horizontal
overflow. The main weakness is product cohesion: the AI-review feature, the most
advanced part, still lives in a differently styled, unmerged codebase. As it
stands the product reads as "redesigned core plus a separately styled AI
feature", rather than one complete product.

## P1 - Functional or significant usability issues

### 1. The application is two divergent UIs; AI review is not restyled or merged

- Issue: the Sprint 2 redesign and US08c are separate trees. The modernised
  preview has the teal/ivory navbar and cards; the US08c preview has the older
  plain Bootstrap navbar and a default-styled AI review panel. A first-time user
  sees two different products.
- Impact: the headline AI-assisted triage screen looks inconsistent with the
  rest of the application and undermines cohesion.
- Proposed solution: reconcile the branches, then restyle the AI-review
  templates with the existing design tokens and shared components. No redesign
  is needed.
- Disposition: implemented in the integrated Sprint 2 UI branch (PR #33); the
  redesign and US08c now share one interface.

## P2 - Improvements that would meaningfully enhance the user experience

### 2. AI review page is long and dense

- Issue: one page stacks request information, suggestion details (original,
  staff amendments, effective values), edit/approve/reject forms and full
  history. On mobile this is a very long scroll, and similar value blocks repeat
  in current and historical sections.
- Impact: high cognitive load; the "what applies on approval" answer is buried.
- Proposed solution: progressive disclosure and a compact "what will apply on
  approval" summary near the approval action. Low risk, templates only.
- Disposition: implemented — approval summary, visible output source, progressive
  disclosure and improved history labels.

### 3. Status dropdown keeps the rejected value after a blocked update

- Issue: resolving a request with an active booking is correctly rejected
  (409), but the status select stayed on the rejected "Resolved" value while the
  request's real status remained "In progress".
- Impact: a staff member could think the status changed or repeat the action
  based on a stale control value.
- Proposed solution: after an error, re-render the select from the persisted
  status instead of the submitted value.
- Disposition: implemented (see below).

## P3 - Optional visual refinements and polish

### 4. Dashboard heading is brand-oriented rather than task-oriented

- Issue: the dashboard `h1` was "Welcome to HeatShield" with a marketing-style
  tagline above the workload summary.
- Impact: less useful to staff trying to identify the page quickly.
- Proposed solution: use a task-oriented heading such as "Support request
  overview".
- Disposition: implemented.

### 5. User-menu label is generic

- Issue: the header button read "Staff user" and showed "No email provided" for
  accounts without an email.
- Impact: unclear which staff member is signed in.
- Proposed solution: show the staff member's full name, falling back to the
  username.
- Disposition: implemented for the button label. The email line is unchanged
  because it represents the actual email field.

### 6. "New support request" appears twice

- Issue: it appears in the navbar and again as the page action on the dashboard
  and request list.
- Impact: harmless duplication.
- Proposed solution: no change; retained deliberately because the two entry
  points serve different navigation purposes (global vs contextual).
- Disposition: retained.

### 7. Booking centre selector silently omits full or closed centres

- Issue: full and closed centres are not listed in the booking selector, with
  no explanation.
- Impact: staff may think centres are missing or misconfigured.
- Proposed solution: add a short helper note explaining why unavailable centres
  are not listed.
- Disposition: implemented.

### 8. Review history summaries are repetitive

- Issue: every collapsed history entry reads "View original suggestion and
  staff amendments".
- Impact: harder to scan a long history.
- Proposed solution: differentiate summaries by suggestion number and status.
- Disposition: implemented — entries are labelled by suggestion number and
  status.

### 9. Booking-only dashboard framing is awkward

- Issue: booking-only staff saw the workload tagline followed by "Request Viewer
  or Request Editor access is required."
- Impact: the page looked like an error rather than a role-appropriate landing
  page.
- Proposed solution: give booking-only staff a booking-oriented heading,
  description, explanatory message and a link to Cooling centres.
- Disposition: implemented.

## What already works well

- Login: split layout, accessible password toggle, labelled fields, consistent
  invalid-credential alert, `next` redirect preserved.
- Request list: search plus four filters, a clear empty state, pagination, and a
  correct table-to-card collapse below 992px.
- Create form: summary alert plus per-field errors, `aria-invalid`, retained
  values, clean success redirect.
- Booking: eligible requests and centres are correctly scoped, server-side
  duplicate/full handling, availability refreshes after booking, close-centre
  confirmation, clear reassignment empty state.
- Permissions: editor/viewer/booking-only gates work correctly (viewer has no
  create/edit/status controls; booking-only gets 403 on requests and a
  request-ID input rather than the request selector).
- AI safety: flagged suggestions require a staff-written support option and two
  explicit confirmations; this should not be relaxed.
- Accessibility: one `h1` per page, labelled controls, `role="alert"` errors,
  skip link, visible focus, no duplicate IDs, no horizontal overflow at
  768/390/320px, and no low-contrast text in a full-page scan. Computed contrast:
  white on primary teal 6.49:1, slate on ivory 6.96:1, deep teal on ivory
  9.77:1. Amber `#F4B65F` is 1.79:1 and must stay decorative, never body text.
- Console: no unexpected JavaScript errors; only expected 403/409/400 network
  logs from deliberate permission and validation checks.

## Implemented after review (approved items only)

The following were implemented in the Sprint 2 UI worktree, keeping the
teal/ivory identity, with no new dependencies and no backend changes:

1. Status select now shows the persisted status after a rejected update.
2. Dashboard heading changed to "Support request overview".
3. User menu shows the staff member's full name or username.
4. Booking centre selector explains why closed/full centres are not listed.
5. Booking-only staff get a "Cooling-space bookings" dashboard with a clear
   explanation and a Cooling centres link.
6. AI review restyled with the teal/ivory system, an approval summary, a visible
   output source and progressive disclosure.
7. Flagged suggestions show "Staff support option required" until a staff option
   is entered.
8. Review history entries are labelled by suggestion number and status.
9. Request information card no longer stretches vertically; it sizes to content.
10. The Sprint 2 UI and US08c AI review are integrated in one interface.

Retained: both the navbar and contextual "New support request" buttons.

## Evidence

Browser screenshots from the review and implementation checks are stored
outside the repository, under
`C:\Users\judeo\AppData\Local\Temp\opencode\heatshield-uiux-review`
and `C:\Users\judeo\AppData\Local\Temp\opencode\heatshield-us08c-ui-verify`.
They are not committed.
