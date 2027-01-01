# S2-004 — Telemetry HTTP Ingestion API

- Status: Approved
- Approved by the maintainer on 2027-01-01
- Sprint: 2 · [Backlog](../planning/sprint-2-telemetry-ingestion.md)
- Prerequisites: [S2-001](S2-001-telemetry-sample-domain.md), [S2-002](S2-002-telemetry-persistence.md), [S2-003](S2-003-telemetry-ingestion.md)
- Decisions: [ADR-001](../adr/ADR-001-spec-driven-development.md), [ADR-002](../adr/ADR-002-telemetry-bounded-context.md), [ADR-003](../adr/ADR-003-telemetry-idempotency.md)
- Delivery: Apply the [independent review procedure](../engineering/independent-review.md) to delivery.

## User story and scope

As a trusted producer uploading a sensor reading, I want to resubmit the same measurement
after a lost acknowledgement and learn whether AeroPulse stored it for the first time or
recognized a retry, without overwriting history.

S2-003 already validates and stores one sample. This contract specifies how to expose that operation
synchronously over HTTP. It adds a request contract, acknowledgements, safe errors and
OpenAPI documentation. All examples use synthetic data.

## Request

`POST /api/v1/telemetry/samples` with `Content-Type: application/json`.
The Telemetry presentation adapter owns the following checks, in order. Apply them
before automatic request-body binding. Keep the existing Fleet and system routes unchanged.

1. **Media (415).** Require exactly one Content-Type. Accept only `application/json`
   with either no parameters or a single `charset=utf-8` or `charset="utf-8"`.
   Match tokens and charset values case-insensitively. Allow spaces and tabs around
   the complete value, semicolon and equals sign. Reject duplicate parameters, extra
   parameters, other charsets, malformed or missing headers and vendor +json types.
   Accept only absent Content-Encoding or a single identity coding. Do not decompress.
2. **Size (413).** Accept at most 4,096 body bytes, including whitespace, before
   UTF-8 decoding. Count actual bytes incrementally across chunks, even without
   Content-Length. Stop on the first excess byte without buffering the rest or
   invoking the JSON parser. Never trust a smaller declared size. Media errors win
   over size errors, which win over malformed content. Transport framing rejected
   upstream is outside the operation contract.
3. **Representation (422).** Decode strict UTF-8 without a BOM and parse one JSON
   object locally before coercion. Reject duplicate decoded member names before
   constructing a mapping, including `sample_id` alongside `\u0073ample_id`.
   Reject trailing data, excessive nesting that fails decoding, unpaired surrogates
   in keys or string values, nonstandard numeric constants and nonfinite numbers
   such as `1e400`. Enforce strict JSON types before conversion to UUID or datetime.
   No boolean-to-number, string-to-number or epoch-to-datetime coercion.
4. **Schema and sample (422).** Require exactly the six non-null members below.
   Reject extra keys, arrays or scalar bodies. Use the same operation-local Pydantic
   request model for the decoded object and OpenAPI. Keep domain normalization in S2-001.

```json
{
  "sample_id": "c1b292fe-13c4-48b5-b69d-f2d4d1fd0609",
  "equipment_id": "17372160-d3be-4851-a15a-99e28be28e3a",
  "metric": " Oil_Temperature ",
  "value": 82.5,
  "unit": " °C ",
  "observed_at": "2027-01-01T10:00:00.123456Z"
}
```

| Member | Wire contract |
|---|---|
| sample_id | Producer-generated UUID string in hyphenated 8-4-4-4-12 hex form, either case. One global key per measurement. Persist across retries and restarts. |
| equipment_id | Same UUID syntax. Must reference existing Equipment. No aircraft identifier. |
| metric | String. S2-001 strips and lowercases, then requires 1–64 characters matching `[a-z][a-z0-9_]*`. |
| value | JSON number convertible to finite binary64. Integers and zero are valid. Reject booleans, numeric strings, overflow, NaN and infinities. Equality follows stored binary64 precision. |
| unit | String, trimmed length 1–24, case preserved. Both text fields reject ASCII controls before trimming and unpaired Unicode surrogates. |
| observed_at | Calendar timestamp `YYYY-MM-DDTHH:MM:SS[.fraction] followed by Z or ±HH:MM`, uppercase T/Z, 1–6 fractional digits if present, valid offset and representable UTC instant. Reject naive times, date-only, epoch values, leap seconds and excess precision before coercion. |

Use ASCII digits for the timestamp and offsets. Accept numeric offsets from −23:59
through +23:59 with minutes 00–59. Reject ±24:00 and minute 60. Z, +00:00 and
-00:00 identify the same UTC instant for storage. Offset provenance is not retained.
Require a real calendar date and a UTC result within years 0001–9999.
Never truncate timestamp digits. Measure metric and unit length in Unicode code
points after S2-001 normalization, without additional Unicode normalization.
No server UUID fallback or second idempotency key. A header cannot replace sample_id.

## Outcomes and examples

Return JSON with exactly sample_id in lowercase hyphenated form and outcome.
Wait for successful transaction completion for both outcomes. No Location pointing to an
unimplemented read route.

**201 Created** after first commit

```json
{"sample_id":"c1b292fe-13c4-48b5-b69d-f2d4d1fd0609","outcome":"inserted"}
```

**200 OK** on a matching retry. For the request above, use metric `oil_temperature`,
unit `°C` and time `2027-01-01T11:00:00.123456+01:00` with the same IDs and value.

```json
{"sample_id":"c1b292fe-13c4-48b5-b69d-f2d4d1fd0609","outcome":"replayed"}
```

**409 Conflict** if the producer instead sends 82.6 with that same ID and Equipment.

```json
{"error":{"code":"sample_identity_conflict","message":"Sample ID already used for a different measurement.","field":"sample_id"}}
```

## Error precedence and public contract

Use only the three nested error members shown above. Always include field, using JSON
null where indicated. Codes and fields are machine-readable. Messages are fixed safe text.
Stop at first failing stage. Within invalid requests use one generic error, independent of
which field failed. Apply these rules to this operation only.

| Stage | HTTP | code | field | message |
|---|---|---|---|---|
| Unsupported media or content encoding | 415 | unsupported_media_type | null | Expected application/json with UTF-8 encoding. |
| Body exceeds 4,096 bytes | 413 | telemetry_sample_too_large | null | Telemetry sample exceeds 4096 bytes. |
| Empty, malformed, ambiguous or schema-invalid body, or S2-001 validation error | 422 | invalid_telemetry_sample | null | Invalid telemetry sample. |
| EquipmentNotFound at lookup | 404 | equipment_not_found | equipment_id | Equipment not found. |
| EquipmentReferenceUnavailable during insert | 409 | equipment_reference_unavailable | equipment_id | Equipment reference changed during ingestion. |
| SampleIdentityConflict | 409 | sample_identity_conflict | sample_id | Sample ID already used for a different measurement. |
| Unexpected processing, lookup, storage or commit failure | 500 | telemetry_ingestion_failed | null | Telemetry ingestion failed. |

The two 409s represent alternative outcomes. Never perform a separate duplicate check.
A missing Equipment reference wins over an existing sample ID. Treat reference loss as
a concurrent state change. Producers should reconcile the reference before resubmitting.
An identity conflict requires investigation. Never silently mint a replacement ID.

A timeout, disconnect or 500 can leave the commit outcome unknown. A producer may
resubmit the original ID and measurement. Never promise that a 500 means no row exists.
No automatic server retries. Preserve cancellation and ensure resource cleanup.

## Invariants, transaction and architecture

1. The route or a Telemetry presentation helper it awaits owns the session and
   transaction. Inject a session factory if useful. Never defer the commit to a yield
   dependency finalizer, middleware or background task. Leave Fleet wiring untouched.
2. After wire checks, create one IngestTelemetryCommand with the supplied UUIDs,
   metric, value, unit and timezone-aware observation time. Create one AsyncSession
   and READ COMMITTED transaction. Use `aeropulse.ingestion.build_ingestion_handler(session)`
   and call handle once. The handler constructs the canonical sample, checks Equipment
   once, then stores once. Domain-invalid samples cause no lookup or write. Equipment
   still present remains eligible before, at and after Aircraft retirement.
3. Treat both returned outcomes as provisional. Complete commit exactly once inside
   the awaited operation, then close the session. Only after both succeed may the
   adapter construct a success acknowledgement or send a success response start.
   A transaction context completed inside the operation satisfies this sequence.
4. On failure let the exception leave the transaction. Roll back any active failed
   transaction before closing the session, including after commit rejection. Ensure
   close is attempted even if rollback fails. Translate errors after cleanup. Commit,
   rollback or close failures take the fixed 500 path. Never imply a completed commit
   was undone. Propagate cancellation after cleanup.
5. Map the named domain and application failures only at their corresponding stages.
   Leave driver metadata classification to S2-003. Keep Fleet internals out of
   Telemetry and HTTP and database dependencies out of its domain and application.
   Wire the operation into create_app without global validation overrides.

## OpenAPI and runtime parity

Use the same route-local Pydantic acknowledgement and error models to serialize
responses and declare their OpenAPI schemas. Require all response keys, forbid extras,
and make field required but nullable. Constrain outcome by status. Document both
409 codes as distinct alternatives with examples. For every status in the table
derive the example from the exact code, field and message shown. Replace the default
validation schema only on this operation. Document byte limits, duplicate detection,
precision and normalization in descriptions where schema alone cannot express them.
Do not declare raw string limits that incorrectly reject padded valid input.

## Risks and mitigations

- Do not echo submitted values, historical data, validator input, driver text, SQL,
  stack traces or credentials in errors or application-generated logs. Handle parsing,
  validation and transaction teardown errors locally. Preserve safe 500 responses
  even with debug enabled. Catch unexpected operation failures before framework
  debug handling. If logged, allow only a fixed operation name and category in
  application event data. Never include exception text, exc_info, tracebacks, request
  objects or bound parameters. Keep response and log tests independent.
- Trust assumptions follow ADR-003. The endpoint permits existence inference and
  has no producer authorization. Restrict demonstrations to trusted environments.
  Public access requires a separate security decision.
- The proposed 4 KiB cap leaves space for JSON escapes, formatting and padded fields
  while bounding parser input for one six-field reading. It is an initial policy,
  not a measured producer requirement. It does not bound upstream buffers or request
  rates. S2-006 retains broader operational limits and observability.
- For simultaneous requests the database selects the winner. Use existing uniqueness
  and foreign key guarantees. Do not add process locks, preflight reads or Redis keys.

## Acceptance criteria and required evidence

| ID | Test level | Observable result |
|---|---|---|
| AC1 | HTTP contract | Capture exactly one command with all six example fields, including untrimmed text. Verify exact JSON keys, media type, 201/inserted and 200/replayed. Record handler return, commit completion, close, acknowledgement creation and HTTP response start in that order. |
| AC2 | Raw HTTP | Exercise the wire matrix below with raw bytes and headers. Assert the exact status and safe envelope. Rejections perform zero lookup and storage calls. |
| AC3 | PostgreSQL through HTTP | Register Equipment, use its ID in the example and ignore the first acknowledgement. Replay the normalized equivalent. Independently read one row with both original IDs, oil_temperature, 82.5, °C and 10:00:00.123456 UTC on 2027-01-01. A distinct sample UUID creates a second row. |
| AC4 | Parameterized HTTP | Reuse the UUID with a second existing Equipment, different metric, adjacent binary64 value, case-changed unit or time shifted by one microsecond. Each produces the identity 409 and preserves the winner. For the same ID and missing Equipment, a blank metric yields 422 before lookup. A valid metric yields 404 after one lookup and zero storage calls. |
| AC5 | HTTP and persistence | Distinguish S2-003 reference loss (409) from identity conflict (409), unrelated FK and lookup outage (500). Assert no storage after lookup outage. Verify retirement eligibility. Reuse S2-003 race evidence for exact FK classification. |
| AC6 | Transaction integration | Force a real PostgreSQL commit rejection after provisional insertion. Inject transaction-exit failure after provisional replay. In each case assert rollback of the active failed transaction, session close, no success construction and 500 as the first response status. An independent reader sees no new row after rejection and the unchanged original after replay failure. Retry the rejected insertion successfully. |
| AC7 | Concurrent PostgreSQL requests | Coordinate two independent requests with bounded waits and no sleeps. Equal payloads on one ID yield one 201/inserted and one 200/replayed. Different payloads yield one 201/inserted and one 409/sample_identity_conflict. Verify the one durable row matches the winning request. |
| AC8 | Disclosure and regression | Run with debug on and off. Seed distinctive input, historical values, SQL and driver exception text. Verify no sentinels, traceback or validator detail in errors or application logs. Inspect structured event fields and exception metadata. Preserve Fleet 422 behavior and system endpoints. |
| AC9 | OpenAPI | Verify telemetry tag, operation ID `ingest_telemetry_sample`, required JSON request and response models/examples for 200, 201, 404, both 409 cases, 413, 415, 422 and 500. Validate examples and actual bodies against corresponding models. No default detail array for this 422. Update overview and separate PowerShell/Bash examples with real Equipment IDs and stable retry IDs. |

### AC2 wire matrix

- **415** — missing, duplicate or invalid media header, Latin-1, extra parameters,
  compressed payload. Include malformed oversized data to prove precedence.
- **413** — 4,097 bytes in one chunk and across chunks without Content-Length.
  Include multibyte text and malformed JSON. Verify parsing never starts.
- **422** — empty, malformed UTF-8, BOM, trailing data, duplicate literal and escaped
  keys, missing/extra/null members, arrays, scalars and an unpaired surrogate in
  each string member. Include bad UUID form, controls, normalized lengths 65/25,
  true, quoted numbers, NaN, infinities, 1e400, invalid date, naive or epoch time,
  seven fractional digits, leap second, ±24:00, +01:60 and UTC overflow.
- **Valid** — mixed-case media and quoted UTF-8, 4,096 bytes padded with JSON spaces,
  zero and negative numbers, normalized lengths 1 and 64/24 with padding, a valid
  surrogate pair in the unit, six fractional digits, ±14:00, ±23:59 and both signed
  zero offsets. Compare equivalent instants on replay.

## Validation after approval

Run against disposable PostgreSQL 18 and Redis with AEROPULSE_RUN_EXTERNAL_SERVICE_TESTS=1.
Report skipped tests, actual commands and AC coverage. A client that re-raises server
exceptions alone cannot establish the public error response.

```bash
uv lock --check
uv run --locked --group migration alembic upgrade head
uv run --locked --group migration alembic check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest tests/integration/api tests/integration/telemetry --no-cov
uv run --locked pytest
```

## Non-goals

No GET route, batch ingestion, telemetry correction, schema migration, new dependency,
broker, authentication, rate limiting, new metrics platform or Fleet lifecycle change.
Time-window reads belong to S2-005 and broader resource guardrails to S2-006.

## Approval record

The maintainer approved the revised specification under ADR-001, including all
nine acceptance criteria and these decisions.

1. Use POST /api/v1/telemetry/samples with producer sample_id, 201 inserted,
   200 replayed and the defined 404, distinct 409 and sanitized 500 responses.
2. The awaited presentation operation owns the transaction. Complete commit and
   session closure before constructing either success acknowledgement.
3. Enforce the strict media and raw JSON rules locally. Check media (415) before
   size (413) and representation or sample validation (422).
4. Accept offsets through ±23:59 and both signed zero offsets as UTC instants.
   Preserve at most six fractional digits and reject excess precision.
5. Cap each body at 4,096 bytes now. Keep broader resource controls in S2-006.

## Open questions

None. Reopen review before changing any approved behavior.
