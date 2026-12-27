# S2-002 — Telemetry Persistence & Idempotent Storage

- Status: Draft
- Sprint: 2 — Telemetry Ingestion Foundation
- Depends on: [S2-001](S2-001-telemetry-sample-domain.md)
- Decisions: [ADR-001](../adr/ADR-001-spec-driven-development.md), [ADR-002](../adr/ADR-002-telemetry-bounded-context.md), [proposed ADR-003](../adr/ADR-003-telemetry-idempotency.md)

## Story and scope

As a telemetry producer recovering from a lost acknowledgement, I want to resubmit a
measurement safely so that a retry cannot distort the maintenance history of an asset.

Deliver one persistence port, a PostgreSQL adapter, Alembic metadata integration, one
forward migration after 20261101_0005 and PostgreSQL integration tests. Accept one
validated TelemetrySample per call. Leave the existing Fleet tables and public API unchanged.

## Proposed contract

| Input relative to committed storage | Observable outcome | Persistent effect after commit |
|---|---|---|
| Unused ID, existing equipment | Inserted | One new row |
| Existing ID, same canonical fields | Replayed | No write to the original row |
| Existing ID, any changed field | Identity conflict | Preserve the original |
| New ID, otherwise identical measurement | Inserted | Two independent rows |
| Unused ID, unknown equipment | Reference failure | No orphan |
| Unrelated constraint or database failure | Storage failure propagated | No false success |

For a reused ID compare equipment UUID, metric, value, unit and observation instant.
Use the S2-001 normalized fields. Compare finite binary64 values exactly, including
numeric equality of signed zero. Preserve unit case and Unicode. Use UTC instant
equality at microsecond precision. Do not compare rounded values, raw timestamp text
or approximate floats. The adapter returns a distinct inserted or replayed outcome.
A conflict must be distinguishable from infrastructure errors without inspecting messages.

Example with valid equipment E and sample ID A, each representing a UUID:

| ID | Input metric | Value | Unit | Observed time | Expected in sequence |
|---|---|---:|---|---|---|
| A | ` RPM ` | 800 | rpm | 2026-12-27T11:00:00.123456+01:00 | Inserted |
| A | rpm | 800 | rpm | 2026-12-27T10:00:00.123456Z | Replayed |
| A | rpm | 801 | rpm | 2026-12-27T10:00:00.123456Z | Conflict |
| B | rpm | 800 | rpm | 2026-12-27T10:00:00.123456Z | Inserted |

Final state contains A and B at 800 rpm.

## Acceptance criteria and required evidence

| ID | Behavior to prove | Evidence |
|---|---|---|
| AC1 | All six fields are required. Store UUIDs, bounded canonical metric (1–64), unit (1–24), double precision value and timezone-aware timestamp. | Read a committed row through another session. Check Unicode, case, UTC offset conversion, nonzero microseconds and a value that loses precision in binary32. |
| AC2 | A normalized replay is a no-op in the same transaction and after commit. | Run the equivalent inputs above. Verify a single row and no replacement of the original. |
| AC3 | Changing any one field under the same ID conflicts. | Parameterize all five fields, including a different existing Equipment, unit case, adjacent float and one microsecond. Verify original after rollback. |
| AC4 | Equal readings with distinct IDs coexist. | Verify both rows for the same equipment, metric and instant. |
| AC5 | Caller controls the transaction. | Before commit, an independent reader sees no insertion. Rollback leaves no row and the ID can be inserted again. |
| AC6 | Concurrent attempts resolve consistently. | Independent sessions contend for one key. Test identical submissions, conflicting submissions, and first writer rollback. Expect one durable winner, replay or conflict after commit, and insertion after rollback. |
| AC7 | Database prevents invalid data and broken references. | Direct inserts reject nulls, invalid metric syntax, empty or ASCII-control units, overlength text, NaN and both infinities. Verify unknown Equipment fails and referenced Equipment deletion is restricted. |
| AC8 | No unrelated error is classified as a duplicate. | Exercise a non-key failure, roll back and verify a valid subsequent transaction succeeds. Check conflict text excludes prior measurement data. |
| AC9 | Migration is reproducible and isolated. | Fresh install and populated 0005 upgrade reach one head. Inspect named PK, FK and checks. Verify Fleet data, drift check and disposable downgrade/re-upgrade. |
| AC10 | Preserve context boundaries and existing behavior. | Review imports and confirm no API, dependency, historical migration or Fleet behavior change. Run the entire suite. |

## Risks and mitigations

Use parameterized statements and no payload logging. Avoid exposing driver exceptions to
future clients. A primary-key collision must never overwrite a measurement. Bound test
waits and synchronize concurrent connections explicitly without sleeps. Use a disposable
database, random test identities and scoped cleanup in child-first order. Downgrade
removes stored telemetry and must only be exercised on disposable fixtures.

## Non-goals

S2-003 owns the application command, Equipment lookup and transaction orchestration.
S2-004 owns HTTP semantics. S2-005 owns bounded reads and query-driven indexing.
Exclude retries inside the repository, batch writes, retention, updates, corrections,
sensor ranges, freshness rules, lifecycle policy, caching, brokers and new dependencies.

## Validation after approval

Start isolated PostgreSQL and Redis. Enable the external test flag as described in
[CONTRIBUTING](../../CONTRIBUTING.md). Use the same session for all commands.

```bash
uv lock --check
uv run --locked --group migration alembic heads
uv run --locked --group migration alembic upgrade head
uv run --locked --group migration alembic current
uv run --locked --group migration alembic check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest tests/integration/telemetry --no-cov
uv run --locked pytest
```

Record actual results per AC in the PR. A skipped database test provides no evidence.
Keep the full-suite 90% gate. Require independent test and security review.

## Open questions for the maintainer

1. Can producers guarantee stable, globally unique IDs across retries and restarts?
   Proposed answer is yes. Different IDs represent separate measurements.
2. Should an existing ID with different canonical fields always conflict, even across
   equipment? Proposed answer is yes, with no disclosure of the original fields.
3. Is restricting physical Equipment deletion while samples exist acceptable?
   Proposed answer is yes. Equipment lookup remains in S2-003.

Resolve these questions, record the decision in ADR-003 and update both statuses
before handing this story to the implementation agent.
