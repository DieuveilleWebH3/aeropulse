# S2-003 — Telemetry ingestion application use case

- Status: Draft
- Sprint: 2
- Depends on [sample validation](S2-001-telemetry-sample-domain.md) and [storage](S2-002-telemetry-persistence.md)
- Decisions: [ADR-001](../adr/ADR-001-spec-driven-development.md), [ADR-002](../adr/ADR-002-telemetry-bounded-context.md), [ADR-003](../adr/ADR-003-telemetry-idempotency.md)

## User story

As a telemetry producer, I want one validated reading associated with existing Equipment
so that retries preserve the original measurement and unknown references cannot create history.

## Scope and proposed contract

One command carries a producer sample UUID, Equipment UUID, metric, value, unit and
observation time. The handler returns the existing StorageOutcome or raises a typed
failure. The following steps define precedence. Stop at the first failure.

1. Construct TelemetrySample using S2-001. Preserve the precise TelemetryDomainError
   subtype. Perform no I/O for invalid input.
2. Call the Telemetry application port `async EquipmentReferenceLookup.exists(equipment_id: UUID) -> bool`
   once. False raises Telemetry's own EquipmentNotFound before any ID collision check.
   Lookup failures propagate to the caller. Never convert an outage to false.
3. Pass the canonical sample once to TelemetrySampleRepository.store. Preserve
   StorageOutcome.INSERTED, StorageOutcome.REPLAYED and SampleIdentityConflict as
   defined in S2-002. Never generate an ID, compare raw input or retry automatically.
4. If a valid reference disappears before a new insert, surface the typed
   EquipmentReferenceUnavailable failure. All unrelated storage failures propagate
   to the caller for rollback. Never return an outcome on failure.

### Equipment lifecycle proposed for maintainer approval

For S2-003, eligibility depends solely on the existence of the referenced Equipment.
Aircraft retirement leaves the Equipment reference valid. Accept readings observed
before, exactly at or after retirement, including delayed uploads and retries.
Do not consult Aircraft status or impose freshness or retirement cutoffs. This rule
does not change Fleet registration restrictions or grant producer authorization.

### Transaction and context boundaries

The caller composes both adapters with the same AsyncSession and READ COMMITTED
transaction. The handler owns neither the session nor commit, rollback or close.
Only a successful commit establishes durability. After a database failure, the
caller must roll back before reusing the session. A commit failure must reach the
caller even when the handler returned INSERTED.

The lookup returns a boolean only. Keep Fleet aggregates, exceptions, repository
types and SQLAlchemy outside Telemetry application and domain code. A composition
adapter may use Fleet's public query interface and translate only its specific
missing-Equipment result. No Telemetry module imports Fleet persistence internals.

The existing restrictive FK remains the final integrity guarantee. Preserve the
S2-002 repository's raw integrity-error contract for direct callers. At the ingestion
adapter boundary, translate only an insert failure with SQLSTATE 23503 **and**
constraint name `fk_telemetry_sample_equipment_id_equipment`. Inspect structured
driver metadata. Never match error text or catch every IntegrityError as a missing
reference. If metadata is absent, propagate the original failure. The application
handler must not inspect driver errors. SQLSTATE 23001 belongs to the competing
restricted DELETE on PostgreSQL 18.

## Acceptance criteria and required evidence

| ID | Test level | Required behavior |
|---|---|---|
| AC1 | Unit | Parameterize invalid sample ID, Equipment ID, metric, value, unit and timestamp. Assert the exact S2-001 subtype and zero calls to both ports. |
| AC2 | Unit and PostgreSQL | First commit sample A for E1. Resubmit A against a missing E2. Expect EquipmentNotFound, zero storage calls and no change to A. The original E1 still exists. |
| AC3 | Unit and PostgreSQL | Both UUIDs are preserved. Lookup occurs once before a single canonical write. Verify INSERTED and all six persisted fields after commit. |
| AC4 | Unit and PostgreSQL | Replay after commit with equivalent normalized metric, unit whitespace and the same instant at another UTC offset. Expect REPLAYED and one unchanged row. |
| AC5 | Parameterized | Reuse the ID and change one canonical field at a time per S2-002 AC3. Cover a second existing Equipment, metric, adjacent binary64 value, unit case and an instant one microsecond later. Preserve SampleIdentityConflict and the original row. |
| AC6 | Unit and adapter | Lookup failure prevents storage. Storage failure follows one successful lookup. Assert no retries, false success or swallowed exceptions. Test an unrelated 23503 constraint, missing metadata and another integrity error. Only the exact insert FK maps to EquipmentReferenceUnavailable. |
| AC7 | PostgreSQL | Prove caller ownership, visibility, rollback, key reuse and both deletion orderings below. |
| AC8 | PostgreSQL | Retire the parent Aircraft with Equipment still present. Submit distinct samples observed immediately before, at and after retirement. Commit all three and replay one. Verify the parent remains retired. |
| AC9 | Architecture and regression | Check application and domain imports automatically for Fleet, infrastructure, SQLAlchemy, driver and HTTP dependencies. Verify both absolute and relative internal imports. Review adapter placement, run regression checks and confirm no schema drift. |

### AC7 transaction scenarios

Use disposable PostgreSQL 18, real independent sessions, unique test identities and
bounded waits. Synchronize at observable transaction points without timing sleeps.

| Scenario | Arrangement | Observable result |
|---|---|---|
| Same session and commit | Create Equipment in an open caller transaction, then ingest against it before commit. | Lookup succeeds. A separate reader sees neither Equipment nor sample before commit and sees both afterward. |
| Rollback and key reuse | For committed Equipment, ingest a new ID, verify the writer sees it and roll back. | A separate reader sees no row. A new transaction can insert the same ID and commit it once. |
| Delete wins | Use previously unreferenced Equipment and a fresh sample ID. Pause after a positive lookup. Commit deletion in a second session, then resume the insert. | EquipmentReferenceUnavailable reaches the caller. Roll back ingestion. No sample or orphan exists. |
| Insert wins | Hold a completed insert uncommitted. Start a competing Equipment deletion, confirm blocking, then commit ingestion. | The deletion fails with 23001. Roll back the deleting session. An independent reader finds both original rows. |

Use the production lookup and storage adapters for race tests. A test-only wrapper
may coordinate the pause. Reuse S2-002 concurrency fixtures where practical. Do not
add production synchronization hooks or an extra lock to make tests pass.

## Risks and mitigations

Keep readings, previous Equipment IDs, SQL text, driver details and constraint names
out of application-generated messages and logs. Verify conflict and reference errors
using distinctive sentinel values. Unexpected failures remain internal to the caller.
S2-004 owns safe translation to public HTTP responses. The handler must not log raw
exceptions, commands or sample payloads.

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

The proposed lifecycle rule and the rest of this draft require maintainer approval.
Confirm that an existing Equipment reference is sufficient even for observations
made after retirement. If a cutoff is required, define its equality boundary and
the treatment of replays before approval. Keep this spec Draft until resolved.
