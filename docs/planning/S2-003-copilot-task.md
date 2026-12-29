# S2-003 — Copilot handoff

Branch from dev with S2-002 present. Suggested branch name is
`sprint-2/s2-003-telemetry-ingestion`.

## Specification review

Use Architect & Documentation in read-only mode.

> Read [S2-003](../specs/S2-003-telemetry-ingestion.md), ADR-001 through ADR-003,
> the existing Fleet Equipment queries, and the Telemetry storage port. Check error
> precedence, the distinction between event time and arrival time, rollback behavior
> and context boundaries. Identify ambiguities by AC number. Do not edit or approve.

## Implementation and independent review

Use Spec Delivery Orchestrator only after approval.

> Follow S2-003 and repository instructions. Stop on a missing approval or an ADR
> conflict. Inspect the working tree and staged diff before assigning work. If the
> implementation already exists, review it without rewriting it. Otherwise delegate
> the approved change to Backend Engineer. Require Test Engineer to derive cases
> independently, including failure precedence and a caller rollback. Ask Security &
> Quality Reviewer to check data disclosure, cross-context imports and integrity
> under concurrent deletion. Report which specialists actually ran, AC1–AC9 evidence,
> exact commands, skipped checks and unresolved findings. No HTTP work, commits,
> pushes, approval or merge. Leave sign-off to the maintainer.
