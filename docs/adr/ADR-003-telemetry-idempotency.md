# ADR-003 — Store immutable telemetry in PostgreSQL by sample UUID

- Status: Proposed
- Date: 2026-12-27
- Reviewers: AeroPulse maintainers
- Related: [ADR-001](ADR-001-spec-driven-development.md), [ADR-002](ADR-002-telemetry-bounded-context.md), [S2-002](../specs/S2-002-telemetry-persistence.md)

## Decision requested

Can each producer generate a globally unique measurement UUID once and reuse it across
retries, including after a restart? If yes, adopt this key and the conflict policy below.
If an upstream system only guarantees uniqueness per device, revisit the key before approval.

## Context and drivers

A sender can lose an acknowledgement after a successful commit. A second submission must
preserve the first measurement. At the same time, two sensors can report the same metric
on the same equipment at the same instant, especially with coarse clocks. Silently merging
those readings would corrupt the history used for later health analysis.

S2-001 already supplies an immutable, canonical sample. Fleet owns equipment identity.
PostgreSQL, async SQLAlchemy and Alembic already operate in the monolith. There is no
current throughput or retention evidence that justifies a second datastore.

## Proposed decision

Use a Telemetry-owned PostgreSQL table with the sample UUID as its sole unique key.
Use the same database transaction for storage and conflict resolution. Compare all
canonical measurement fields on replay. A different payload under an existing key is
an explicit conflict. Corrections require a separate future business decision.

Use an insert targeting the primary key with ON CONFLICT DO NOTHING and RETURNING.
On collision, read the winner in a **second statement** under READ COMMITTED. This
gives the reader a fresh snapshot after a concurrent writer commits. A same-statement
fallback can miss that row. A rolled-back first writer leaves the key available.
If a winner cannot be read, surface a storage failure. Never guess a replay, retry
indefinitely, update the row or swallow an unrelated integrity failure.

The caller supplies the session and controls commit and rollback. A successful insert
is provisional until commit. A lost acknowledgement can be resolved by resubmitting
the original ID and canonical payload. This guarantee lasts while the row exists.

Use a restrictive foreign key to equipment.id as the final integrity check. This
couples database migrations and deletion order across contexts. It prevents orphan
samples even if a Fleet check races with deletion. S2-003 owns the application-level
lookup through a port, including any lifecycle policy. No cross-context domain imports.

Alembic currently sees only Fleet metadata. Compose both schemas at the migration
boundary with resolvable FK targets, for example through a neutral metadata registry
and explicit schema loading. Keep table definitions in their owning contexts.
Avoid importing Fleet persistence in Telemetry or declaring a second Equipment table.
Keep historical migrations self-contained. Verify actual constraint names against
PostgreSQL to catch duplicate naming prefixes.

## Alternatives and trade-offs

| Alternative | Reason to defer |
|---|---|
| Unique equipment, metric and observation time | Can collapse independent samples and treats clock precision as identity. |
| Server-generated UUID for every submission | A retry following a lost acknowledgement creates a second row. |
| Payload hash | Collapses identical independent readings and requires a durable serialization policy. |
| Redis deduplication or an external broker | Adds expiry and dual-write failure modes to an invariant PostgreSQL can enforce. |
| Application-only Equipment check | Cannot independently prevent orphan rows from concurrent operations or other writers. |

## Consequences and review triggers

Reusing a key for another equipment item must never reveal the previous payload.
A new ID for every retry defeats deduplication. Global UUID uniqueness assumes trusted
producers in the current demonstrator. Reconsider key scope before multi-tenant ingestion,
source-local identifiers, data expiry, sharding, or extraction of Fleet into another service.
Measure write contention and query plans before adding partitioning or specialised storage.
