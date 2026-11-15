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
4. Create a Pull Request to merge into `main`.
5. Describe the changes and include relevant test results.
6. Ask another team member to review the code.
7. Address any important review comments.
8. Merge only after the review is approved and the required tests pass.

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
