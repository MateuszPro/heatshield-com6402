# HeatShield — GitHub Collaboration Rules

## Branch Naming

Each developer works on a separate branch for their task.

Branch names follow this format:

`feature/US04c-booking`

Examples:
- `feature/US04c-booking` — New functionality
- `fix/US04d-validation` — Bug fixes
- `docs/US03a-collaboration` — Documentation changes

## Pull Request Workflow

1. Create a branch from `main`.
2. Make changes and commit them to your branch.
3. Test your changes.
4. Create a Pull Request to merge into `main`. The description follows the template in `.github/pull_request_template.md`.
5. Describe the changes, link the Trello card and include test evidence (tests added or run and their result, or "documentation only").
6. Ask another team member to review the code.
7. Address any important review comments.
8. The author merges their own Pull Request once it has at least one approving review from another team member, all review comments have been addressed, and the CI run (the Tests workflow) has passed. This is a team convention: GitHub does not enforce it, because only the repository owner can turn on branch protection.

Keep Pull Requests small: one user story, or one part of it, per Pull Request. Split larger work into parts (for example US08b part 1 and part 2) so each can be reviewed in one sitting.

## Code Review Responsibilities

- Mateusz reviews Jude's code.
- Jude reviews Andre's code.
- Andre reviews Mateusz's code.

Developers must not approve their own Pull Requests.

## General Rules

- Do not commit passwords, API keys or other secrets.
- Keep commits clear and related to the task.
- Link Pull Requests to the relevant Trello cards.
- Keep `main` as the reviewed version of the project.
