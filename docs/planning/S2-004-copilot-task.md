# S2-004 — Spec Delivery Orchestrator assignment

Use the existing branch `sprint-2/s2-004-telemetry-http-ingestion` targeting `dev`.
The maintainer approved the [HTTP contract](../specs/S2-004-telemetry-http-ingestion.md)
on 2027-01-01. It is the source of truth for AC1–AC9. Implementation and merge
remain separate from specification approval.

## Assignment

Select Spec Delivery Orchestrator in a fresh session and provide this file.

> Coordinate delivery of S2-004 under ADR-001 through ADR-003. Verify the approved
> specification, sprint ticket, repository instructions, architecture guide and
> path-specific instructions. Read the existing S2-001 through S2-003 contracts and
> implementation. Confirm the S2-003A workflow is available. Preserve existing work.
> Start with needs, plan, risks, mitigations and validation. Stop on a contract
> conflict and identify the AC and decision needed. Never silently change the spec.
>
> 1. Architect & Documentation checks the approved design against the current tree.
>    Confirm that the route can use the existing composition root without changing
>    Fleet validation or moving transaction control into the application handler.
> 2. Backend Engineer implements the single approved POST and its tests. Keep raw
>    input checks local and bounded before automatic binding. Preserve precedence,
>    decoded key uniqueness and timestamp precision. Call build_ingestion_handler
>    with the caller's session. Complete commit and close before building success.
>    Document actual OpenAPI responses and runnable PowerShell and Bash examples.
>    Leave schema, dependencies, other endpoints and agent permissions unchanged.
> 3. Have the implementing agent run the specification's validation commands with
>    disposable PostgreSQL 18 and Redis. Report external-service settings by flag
>    only. Record commands, outcomes, skips and any unavailable checks.
> 4. Request independent read-only passes on the same complete snapshot. Test
>    Engineer derives cases from AC1–AC9. Prioritize raw chunks at 4096/4097 bytes,
>    escaped duplicates, no I/O on invalid input, lost acknowledgement, concurrent
>    writes, real commit rejection and replay exit failure. Security & Quality
>    Reviewer checks disclosure in debug mode, failure precedence, cleanup, first
>    response status and OpenAPI parity. Do not share the implementer's verdict.
> 5. Return an AC1–AC9 table with changed paths, test names, observed results and
>    gaps. Identify actual reviewers, findings by severity, unresolved risks and
>    readiness for human review. Keep withheld or missing evidence INCOMPLETE.
>    Stop completion for BLOCKER or HIGH findings. Do not commit, push, approve,
>    merge or mark the specification Implemented.

## Review evidence

Follow the [independent review procedure](../engineering/independent-review.md).
If Git evidence is inaccessible, request a maintainer-inspected merge-base-to-index
export against origin/dev. Include new implementation files in the index before
export. Reconcile all paths and exclusions, including the specification and this
assignment. Keep private artifacts out of Git. Regenerate after changes and repeat
affected reviews. Record snapshot identifiers and reviewer outcomes in the PR.

## Architecture rationale

The existing composition root can bind both ports to the same transaction. The new
behavior is local to one HTTP operation. ADR-001 through ADR-003 remain sufficient
while that holds. Reassess if the design changes global API behavior or transaction
ownership. Keep acknowledgement distinct from scheduling future work.

| Alternative | Consequence |
|---|---|
| Put Equipment in both path and body | Adds a mismatch rule and duplicates the reference. |
| Return 202 | Suggests asynchronous processing without a job or status contract. |
| Return 201 for every attempt | Misstates whether a replay created a row. |
| Collapse both reference failures into 404 | Hides a concurrent loss after successful lookup. |
| Replace validation errors application-wide | Risks changing existing Fleet clients. |
| Accept arbitrary timestamp precision | Lets distinct measurements collapse during conversion. |
