# S2-003 — Telemetry ingestion application use case

- Status: Draft
- Sprint: 2
- Depends on [sample validation](S2-001-telemetry-sample-domain.md) and [storage](S2-002-telemetry-persistence.md)
- Decisions: [ADR-001](../adr/ADR-001-spec-driven-development.md), [ADR-002](../adr/ADR-002-telemetry-bounded-context.md), [ADR-003](../adr/ADR-003-telemetry-idempotency.md)

## User story

As a telemetry producer, I want one validated reading associated with existing Equipment
so that retries preserve the original measurement and unknown references cannot create history.

## Scope and contract

Accept a single command with a producer sample UUID, Equipment UUID, metric, value,
unit and observation time. Validate through TelemetrySample before I/O. Ask Fleet
about the requested Equipment through a Telemetry-owned port. Only call storage
after a successful lookup. Use the same caller-owned transaction for both steps.

An outcome is provisional until the caller commits. A failure must reach the caller
so that the transaction can roll back. Never mint a new ID, commit inside the handler
or automatically retry. Preserve ADR-003 replay and conflict semantics.

## Acceptance criteria

| ID | Scenario | Evidence required |
|---|---|---|
| AC1 | Invalid measurement | Preserve the typed domain error. No lookup or storage call. |
| AC2 | Equipment missing | Return a distinct application failure before storage, even if the sample ID was used previously. |
| AC3 | Valid measurement | Store canonical fields once, preserving both UUIDs. Return inserted. |
| AC4 | Equivalent retry | Return replayed. Keep one row across committed transactions. |
| AC5 | Existing ID with changed payload for known Equipment | Report identity conflict without exposing the original measurement or overwriting it. |
| AC6 | Lookup or storage unavailable | Propagate unexpected failures without retries or false success. |
| AC7 | Transaction control | Prove same-session visibility of uncommitted Equipment, isolation from a second reader and rollback of the measurement. |
| AC8 | Late arrival | An existing Equipment item can receive historical readings after Aircraft retirement. |
| AC9 | Boundary | Application imports no Fleet implementation, transport, driver or SQLAlchemy. Confirm full regression suite and no schema drift. |

## Risks and mitigations

Invalid input takes precedence over lookup. Missing Equipment takes precedence over ID
collision detection. A concurrent delete must not create an orphan. Keep the restrictive
foreign key as a final check. Do not infer sensor freshness or authorization from an
Equipment lookup. Do not log readings or return database details to producers.

## Non-goals

No HTTP routes or status codes, schema changes, batch processing, time-window queries,
new dependencies, sensor ranges, anomaly detection or changes to Fleet retirement.

## Validation

Use disposable PostgreSQL 18 and Redis with AEROPULSE_RUN_EXTERNAL_SERVICE_TESTS=1.
Report the test evidence for each AC and any skipped checks during independent review.

```bash
uv lock --check
uv run --locked --group migration alembic upgrade head
uv run --locked --group migration alembic check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest tests/unit/telemetry tests/integration/telemetry --no-cov
uv run --locked pytest
```

## Open questions

Does Equipment existence alone allow delayed readings after retirement? Proposed answer
is yes. The application does not impose a time cutoff based on Aircraft retirement.
