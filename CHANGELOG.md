# Changelog

All notable changes to AeroPulse are documented in this file.

AeroPulse follows semantic versioning. During the `0.x` series, the project is still under
active development and public APIs may evolve between minor releases.

## [Unreleased]

### S2-004 · Staged for review

The approved specification is committed. The following implementation changes
are staged in the reviewed working tree and have no implementation commit yet.

- **HTTP API.** `POST /api/v1/telemetry/samples` accepts one reading for existing
  Equipment. After commit and session closure, a new UUID returns `201 inserted`
  and a matching retry returns `200 replayed`. Keep the same producer UUID when
  retrying after a lost acknowledgement.
- **Validation.** The operation checks media type before the 4,096-byte body limit,
  then decodes strict UTF-8 JSON. It rejects duplicate keys, non-finite numbers,
  timestamps without offsets and fractions beyond microsecond precision.
- **Errors.** Missing Equipment returns 404. Reference loss during insertion and
  changed data under a reused UUID have distinct 409 codes. The contract also
  defines 413, 415, 422 and 500 responses.
- **Documentation and tests.** Add a Telemetry tag, OpenAPI examples, PowerShell
  and Bash retry examples, HTTP contract tests and PostgreSQL tests for concurrent
  submissions, replay, retirement and commit rejection.

### Sprint 2 · Committed changes

**Upgrade guidance.** Apply Alembic revision `20261227_0006` before using ingestion.
It follows `20261101_0005` and creates the telemetry sample table. Equipment with
stored samples cannot be deleted. Aircraft retirement leaves its Equipment eligible
for historical and subsequent readings. The HTTP operation assumes trusted producers.

#### Specifications and sample validation

| Committed | Commit | Change |
|---|---|---|
| 2026-11-22 | [`cd6a4e4`](https://github.com/DieuveilleWebH3/aeropulse/commit/cd6a4e4021b620c3d883a55ccb3ba4defd56ab85) | Adopt spec-driven delivery in ADR-001 and establish the Telemetry boundary in ADR-002. Add the Sprint 2 plan, sample spec, issue form, orchestration profile and delivery prompts. |
| 2026-11-22 | [`dd2dc7c`](https://github.com/DieuveilleWebH3/aeropulse/commit/dd2dc7c362059480f27dad3bc11bbeed709a4335) | Merge [PR #8](https://github.com/DieuveilleWebH3/aeropulse/pull/8) — Spec-driven development and Telemetry architecture. |
| 2026-11-22 | [`84b085b`](https://github.com/DieuveilleWebH3/aeropulse/commit/84b085b795cb42b484457fe40b18c13f30ae53fa) | Introduce immutable telemetry samples with UUID references, normalized metrics, case-preserving units, finite numeric values, UTC observation times and typed validation errors. |
| 2026-11-22 | [`598d439`](https://github.com/DieuveilleWebH3/aeropulse/commit/598d43960cb00cbf5bcfc7bfc401a81b484bf5e9) | Record completion of the sample domain specification after validation. |
| 2026-11-22 | [`33dc6fc`](https://github.com/DieuveilleWebH3/aeropulse/commit/33dc6fc25a1bbfced5a2d37d6ba7ee696d8f7385) | Merge [PR #9](https://github.com/DieuveilleWebH3/aeropulse/pull/9) — Telemetry sample domain. |
| 2026-12-27 | [`b6fea5b`](https://github.com/DieuveilleWebH3/aeropulse/commit/b6fea5bbadfb025d8d8f962fbce508ef88234b88) | Update the locked filelock dependency from 4.2.5 to 4.3.0. |
| 2026-12-27 | [`23ecf1d`](https://github.com/DieuveilleWebH3/aeropulse/commit/23ecf1d4de69a71d4ad9b02f157e1a6143f38b4d) | Merge [PR #10](https://github.com/DieuveilleWebH3/aeropulse/pull/10) — filelock update. |
| 2026-12-27 | [`bc4b3c4`](https://github.com/DieuveilleWebH3/aeropulse/commit/bc4b3c4e8e0f2e470aa7f5775b66a7992a168699) | Translate UTC conversion overflow into a domain validation failure and test out-of-range observations. |
| 2026-12-27 | [`0336bf5`](https://github.com/DieuveilleWebH3/aeropulse/commit/0336bf51a4c573d6f2b8d5f2674f45b29ed76243) | Merge [PR #11](https://github.com/DieuveilleWebH3/aeropulse/pull/11) — UTC range validation. |

#### Developer workflow and release tooling

| Committed | Commit | Change |
|---|---|---|
| 2026-12-27 | [`b3bfd81`](https://github.com/DieuveilleWebH3/aeropulse/commit/b3bfd810c13822ebd326f258d0de3617bdd3a731) | Clarify local environment setup, disposable services, development branches, release branches and pre-push validation in the contributor guide and README. |
| 2026-12-27 | [`e13e416`](https://github.com/DieuveilleWebH3/aeropulse/commit/e13e416b1abb6f5cadccb5fc4c24fbd8d4e55cb0) | Merge [PR #12](https://github.com/DieuveilleWebH3/aeropulse/pull/12) — Contribution workflow. |
| 2026-12-28 | [`840120e`](https://github.com/DieuveilleWebH3/aeropulse/commit/840120e9e9c0c39b23f7cd1d0df56a5a3179e514) | Enable delegated Security & Quality review. Require the orchestrator to report unavailable reviewers and request a manual pass. |
| 2026-12-28 | [`e732a6f`](https://github.com/DieuveilleWebH3/aeropulse/commit/e732a6fc88902cc53e31d6fd9eb7e8bfcd80619b) | Merge [PR #13](https://github.com/DieuveilleWebH3/aeropulse/pull/13) — Independent reviewer delegation. |
| 2026-12-28 | [`6999ca5`](https://github.com/DieuveilleWebH3/aeropulse/commit/6999ca503a10a1a7413b88ed350a23ad0da476c6) | Correct the PowerShell release instructions to select one wheel and one source archive, sort the checksums and write an ASCII manifest. |
| 2026-12-28 | [`199f801`](https://github.com/DieuveilleWebH3/aeropulse/commit/199f8012133c6ad67deb567efe9e7ad24d8d03bd) | Merge [PR #14](https://github.com/DieuveilleWebH3/aeropulse/pull/14) — Release checksum instructions. |

#### Persistence, ingestion and independent review

| Committed | Commit | Change |
|---|---|---|
| 2026-12-28 | [`d29d1cd`](https://github.com/DieuveilleWebH3/aeropulse/commit/d29d1cd92be272bc633f0ce2c9dd193524f6485e) | Draft ADR-003 and S2-002 for producer-owned identity, retry handling and immutable PostgreSQL storage. |
| 2026-12-28 | [`c8cc99e`](https://github.com/DieuveilleWebH3/aeropulse/commit/c8cc99e7828035e05131d096189ce1b5c30a32cc) | Merge [PR #15](https://github.com/DieuveilleWebH3/aeropulse/pull/15) — Persistence and idempotency proposal. |
| 2026-12-29 | [`5e327af`](https://github.com/DieuveilleWebH3/aeropulse/commit/5e327afb6ee878187efc766408dd1cbe3b16f63d) | Implement ADR-003 and `20261227_0006` with shared migration metadata, a restrictive Equipment foreign key and sample UUID uniqueness. Compare the committed winner in a second statement to distinguish replay from conflict. |
| 2026-12-29 | [`91076c5`](https://github.com/DieuveilleWebH3/aeropulse/commit/91076c52c06ed1894db66e99a18a735c1b062d27) | Correct the PostgreSQL 18 restricted-delete test to expect SQLSTATE 23001 and retain 23503 for an invalid insert reference. |
| 2026-12-29 | [`2eaaf52`](https://github.com/DieuveilleWebH3/aeropulse/commit/2eaaf525926e4ac1ee1bddfc6d33d53015d4e2ed) | Merge [PR #16](https://github.com/DieuveilleWebH3/aeropulse/pull/16) — PostgreSQL telemetry storage. |
| 2026-12-29 | [`c5a1b9e`](https://github.com/DieuveilleWebH3/aeropulse/commit/c5a1b9e7462e43076eb2613bd69209652fc3284d) | Draft the ingestion application specification, Sprint 2 backlog entry and Copilot handoff. |
| 2026-12-29 | [`401b375`](https://github.com/DieuveilleWebH3/aeropulse/commit/401b375ae76f4014725c2887f3b83ab031a1f70d) | Refine ingestion precedence, lifecycle eligibility, transaction ownership and concurrent deletion tests after architecture review. |
| 2026-12-29 | [`427139d`](https://github.com/DieuveilleWebH3/aeropulse/commit/427139d43630a5429f2d6481b19cd3b03c8f3594) | Merge [PR #17](https://github.com/DieuveilleWebH3/aeropulse/pull/17) — Ingestion use-case review. |
| 2026-12-29 | [`963cd3d`](https://github.com/DieuveilleWebH3/aeropulse/commit/963cd3d4c0980fc7b2cd1e7d9d4b93729aefc264) | Implement single-sample ingestion with a Fleet existence lookup and Telemetry storage on one caller-owned session. Preserve history after Aircraft retirement and distinguish a lost Equipment reference from a missing one. |
| 2026-12-29 | [`2e871be`](https://github.com/DieuveilleWebH3/aeropulse/commit/2e871be23c16aa11070cea3bdf6aaf38187e5fa3) | Classify foreign-key failures from direct and explicitly chained driver metadata. Test rollback and successful session reuse after a rejected commit. |
| 2026-12-29 | [`64c2ddf`](https://github.com/DieuveilleWebH3/aeropulse/commit/64c2ddf7681ba0129252ab3b2ae3c114a2369a1d) | Schedule independent review improvements after a staged-only export omitted committed implementation files. |
| 2026-12-29 | [`6de68b3`](https://github.com/DieuveilleWebH3/aeropulse/commit/6de68b369d7d2249d03e37d1b8acf70f3f5399ef) | Reject contradictory error identifiers anywhere in the explicit cause chain. Add regression cases and record S2-002 and S2-003 as implemented. |
| 2026-12-29 | [`3eed8d2`](https://github.com/DieuveilleWebH3/aeropulse/commit/3eed8d21a172d19833dd9e2c21864e5cef3aeaa0) | Merge [PR #18](https://github.com/DieuveilleWebH3/aeropulse/pull/18) — Transactional ingestion and reference races. |
| 2027-01-01 | [`e146976`](https://github.com/DieuveilleWebH3/aeropulse/commit/e14697647ebbc2353de15503dcb50212d810050a) | Export committed and staged changes from the PR merge base. Check target freshness, list exclusions, reject incomplete evidence and document private review, cleanup and manual fallback. Add Git integration tests. |
| 2027-01-01 | [`df5ce7e`](https://github.com/DieuveilleWebH3/aeropulse/commit/df5ce7eae743058d67979f8ed7f43d6fd819f928) | Merge [PR #19](https://github.com/DieuveilleWebH3/aeropulse/pull/19) — Independent review workflow. |

#### S2-004 · Feature branch

| Committed | Commit | Change |
|---|---|---|
| 2027-01-01 | [`ef9f30f`](https://github.com/DieuveilleWebH3/aeropulse/commit/ef9f30fc30c659108bea286ebb72535800cf1efd) | Record approval of the single-sample HTTP contract and assign delivery, including the 4 KiB limit, strict parsing, timestamp precision and commit-before-acknowledgement ordering. |

## [0.1.0] - 2026-11-01

### Added

- Modular-monolith FastAPI application structure with clear presentation, application,
  domain, and infrastructure boundaries.
- PostgreSQL and Redis local runtime dependencies with application readiness checks.
- Async SQLAlchemy persistence and Alembic migration infrastructure.
- Aircraft registration with canonical registration validation and database uniqueness.
- Aircraft retrieval and deterministic offset-based fleet listing.
- Explicit Aircraft lifecycle with idempotent `ACTIVE -> RETIRED` transition and
  `retired_at` persistence.
- Equipment domain model linked to Aircraft.
- Fleet-wide physical Equipment identity based on `(part_number, serial_number)`.
- Equipment registration protected against concurrent Aircraft retirement.
- Equipment retrieval and per-Aircraft listing.
- Stable HTTP business-error envelopes for Aircraft and Equipment APIs.
- Swagger UI, ReDoc, and OpenAPI documentation with AeroPulse project metadata.
- Repository security policy, contribution guidelines, code of conduct, and MIT license.
- Unit, integration, contract, persistence, concurrency, and end-to-end validation.
- Sprint 1 E2E workflows covering complete Fleet lifecycle, physical Equipment identity,
  and representative public failure contracts.

### Engineering

- CPython 3.14 toolchain managed with `uv`.
- Ruff linting and formatting.
- Strict mypy type checking.
- Pytest with branch coverage and a project-wide coverage threshold of at least 90%.
- GitHub Actions CI with PostgreSQL and Redis services.
- Append-only Alembic migration history through revision `20261101_0005`.
- Explicit database integrity constraints for lifecycle, uniqueness, and referential
  integrity.
- Transaction-scoped FastAPI database sessions.
- Conditional persistence updates for retirement concurrency safety.

### API

Sprint 1 exposes:

- `POST /api/v1/aircraft`
- `GET /api/v1/aircraft`
- `GET /api/v1/aircraft/{aircraft_id}`
- `POST /api/v1/aircraft/{aircraft_id}/retire`
- `POST /api/v1/aircraft/{aircraft_id}/equipment`
- `GET /api/v1/equipment/{equipment_id}`
- `GET /api/v1/aircraft/{aircraft_id}/equipment`

Operational endpoints:

- `GET /health`
- `GET /ready`

Interactive documentation:

- `/docs` — Swagger UI
- `/redoc` — ReDoc
- `/openapi.json` — OpenAPI schema

### Scope and safety

AeroPulse `v0.1.0` is an engineering demonstrator built with synthetic/public engineering
data. It is not a certified airworthiness, flight-safety, or maintenance-decision system.

### Known limitations

- Authentication, authorization, and RBAC are not yet implemented.
- Telemetry ingestion is not yet implemented.
- Health scoring, anomaly detection, degradation analysis, and remaining-useful-life
  estimation are planned for later sprints.
- Maintenance recommendations, approval workflows, audit events, and external MRO/work-order
  integration are not yet implemented.
- Offset pagination is intentionally used for the initial Fleet API; cursor pagination may
  be introduced later if measured scale requires it.

### Release history by commit

The original release notes above describe the scope at the
[`v0.1.0` tag](https://github.com/DieuveilleWebH3/aeropulse/releases/tag/v0.1.0). The tables below trace how it was built.
Dates use each commit's recorded local date. Merge rows identify integration events.

#### Sprint 0 · Project foundation

| Committed | Commit | Change |
|---|---|---|
| 2026-10-31 | [`e038cc0`](https://github.com/DieuveilleWebH3/aeropulse/commit/e038cc060667efae6c81505d7c446563766e2843) | Start the project with a README and environment example. |
| 2026-10-31 | [`672babd`](https://github.com/DieuveilleWebH3/aeropulse/commit/672babd73537771bfe7629f6f40a19944124b115) | Define the repository layout, module boundaries and engineering guardrails. Add initial Copilot and pre-commit configuration. |
| 2026-10-31 | [`4e08f40`](https://github.com/DieuveilleWebH3/aeropulse/commit/4e08f40cf9a1fa994931e289bf4cfee5e9531585) | Introduce five specialist agent profiles, path-specific instructions, reusable prompts, story and pull request templates, and the agent strategy. |
| 2026-10-31 | [`0374fca`](https://github.com/DieuveilleWebH3/aeropulse/commit/0374fca75196ec0f524d06a2f1f08f61931d723d) | Bootstrap the Python package and uv build with a pinned Python runtime, lockfile, ignore rules and setup guide. |
| 2026-10-31 | [`337e053`](https://github.com/DieuveilleWebH3/aeropulse/commit/337e05396ccb09dee03fe11d02542583549ebaa3) | Configure Ruff, strict mypy, pytest, branch coverage and pre-commit checks. Add package tests and quality documentation. |
| 2026-10-31 | [`8d88d09`](https://github.com/DieuveilleWebH3/aeropulse/commit/8d88d09e6ebcdc9dd5741cef31f10c1a435c5821) | Add GitHub Actions CI with pinned actions, Python 3.14.10, lock verification, lint, formatting, type checks and tests. |
| 2026-10-31 | [`c9a09b8`](https://github.com/DieuveilleWebH3/aeropulse/commit/c9a09b8aefdeff4b5c817e953d52f6352678fa69) | Merge [PR #1](https://github.com/DieuveilleWebH3/aeropulse/pull/1) — Repository layout, Python toolchain and CI. |
| 2026-10-31 | [`d4fbf65`](https://github.com/DieuveilleWebH3/aeropulse/commit/d4fbf65ad82bb6fddc3575c98ee193c032baebfe) | Introduce the FastAPI factory, validated environment settings, production debug guard and health and readiness probes with tests. |
| 2026-10-31 | [`7b23a73`](https://github.com/DieuveilleWebH3/aeropulse/commit/7b23a73c76153d97566ed1b039ce4b0bed5c2c7a) | Merge [PR #2](https://github.com/DieuveilleWebH3/aeropulse/pull/2) — FastAPI and operational probes. |
| 2026-10-31 | [`2df8bd9`](https://github.com/DieuveilleWebH3/aeropulse/commit/2df8bd924270df567ca952998bdec66afa90688a) | Provision PostgreSQL and Redis through Compose. Manage async resources during application lifespan, check dependencies for readiness and exercise live services in CI. |
| 2026-11-01 | [`8488203`](https://github.com/DieuveilleWebH3/aeropulse/commit/8488203b6a00b1a5b81e3679fc45d7a8f6c3abae) | Remove the hardcoded database test password from CI. Use trust authentication for the disposable CI service and update its connection settings and documentation. |
| 2026-11-01 | [`230ab20`](https://github.com/DieuveilleWebH3/aeropulse/commit/230ab205443b197c894d32a4888eb6975f17c9e2) | Merge [PR #3](https://github.com/DieuveilleWebH3/aeropulse/pull/3) — Local services and CI credentials. |

#### Sprint 1 · Aircraft and Equipment

| Committed | Commit | Change |
|---|---|---|
| 2026-11-01 | [`b04fbfe`](https://github.com/DieuveilleWebH3/aeropulse/commit/b04fbfef0fa821123dbb94cd94473863e444d24b) | Introduce the Fleet domain, canonical aircraft registration, typed failures, repository contract and registration handler with unit tests. |
| 2026-11-01 | [`b2751e2`](https://github.com/DieuveilleWebH3/aeropulse/commit/b2751e21de3667217943c62299e0ff954ebd918f) | Create PostgreSQL aircraft storage and Alembic revision `20261101_0001`. Test uniqueness, transaction visibility and schema constraints. Adopt httpx2, treat Starlette deprecations as errors and add migration checks to CI. |
| 2026-11-01 | [`16d8967`](https://github.com/DieuveilleWebH3/aeropulse/commit/16d8967af1135afcf5a5db3aa0f4604145431684) | Expose aircraft registration over HTTP with request and response schemas, dependency wiring, stable business errors and API tests. |
| 2026-11-01 | [`e70408c`](https://github.com/DieuveilleWebH3/aeropulse/commit/e70408c46a3f35a770f731eb5a8886f589489578) | Separate PowerShell and Bash registration examples to avoid shell-specific JSON quoting failures. |
| 2026-11-01 | [`0a2f5de`](https://github.com/DieuveilleWebH3/aeropulse/commit/0a2f5de21aded2c774334c717d7849ca7dac36c7) | Add aircraft lookup and deterministic paginated listing, domain rehydration, the creation-time and ID index in `20261101_0002`, and the MIT license and package metadata. |
| 2026-11-01 | [`6fbb723`](https://github.com/DieuveilleWebH3/aeropulse/commit/6fbb723027dff3cf2d7ebb3f49d630c4fc00c5cf) | Normalize the aircraft status check constraint in `20261101_0003`. Handle existing and duplicate names and fail explicitly when the constraint is missing. |
| 2026-11-01 | [`70371e8`](https://github.com/DieuveilleWebH3/aeropulse/commit/70371e8868ac4cead38a2ff98117fd5bea568756) | Merge [PR #4](https://github.com/DieuveilleWebH3/aeropulse/pull/4) — Aircraft registration, storage and reads. |
| 2026-11-01 | [`1fa0aac`](https://github.com/DieuveilleWebH3/aeropulse/commit/1fa0aacb54c5597f12e09a921e323b6468765586) | Add idempotent retirement, persisted retirement time and conditional updates in `20261101_0004`. Keep retired aircraft available for reads. |
| 2026-11-01 | [`8f43ffe`](https://github.com/DieuveilleWebH3/aeropulse/commit/8f43ffe744d15f3fe4a5fabca73c337cc37b2504) | Add the Equipment model, registration use case, PostgreSQL repository and `20261101_0005` with physical identity and Aircraft linkage. Add security, contribution and conduct policies, repository profile and package links. |
| 2026-11-01 | [`14066a3`](https://github.com/DieuveilleWebH3/aeropulse/commit/14066a39cb82d3c5cf4e589b52ab0377162302f8) | Expose Equipment registration, individual retrieval and per-Aircraft listing. Add pagination, error mapping, HTTP documentation and contract tests. |
| 2026-11-01 | [`924e27a`](https://github.com/DieuveilleWebH3/aeropulse/commit/924e27a901ac3845f25ff2d11f0ecb1071005db0) | Fix dependency override typing in Equipment API tests and verify that listing returns the expected Equipment instance. |
| 2026-11-01 | [`f93f790`](https://github.com/DieuveilleWebH3/aeropulse/commit/f93f7909c0b5ecda52b208dcf73a097db7915f61) | Merge [PR #5](https://github.com/DieuveilleWebH3/aeropulse/pull/5) — Retirement, Equipment storage and HTTP operations. |

#### Sprint 1 · End-to-end validation and release

| Committed | Commit | Change |
|---|---|---|
| 2026-11-01 | [`0b51135`](https://github.com/DieuveilleWebH3/aeropulse/commit/0b511353a37135dd253b4c0e05f6b5b08e451e8c) | Add the Fleet end-to-end workflow, pytest marker and instructions for exercising the integrated Aircraft and Equipment lifecycle. |
| 2026-11-01 | [`c79f2bb`](https://github.com/DieuveilleWebH3/aeropulse/commit/c79f2bbc575e2f62d883d05c1b297e275db4e9df) | Polish OpenAPI metadata, ordered tags and Swagger UI. Extend Fleet end-to-end failure cases and verify system documentation endpoints. |
| 2026-11-01 | [`2c38a25`](https://github.com/DieuveilleWebH3/aeropulse/commit/2c38a250f902fe4733dd05ebaa7adf4e69aaf138) | Merge [PR #6](https://github.com/DieuveilleWebH3/aeropulse/pull/6) — Fleet end-to-end testing and interactive API documentation. |
| 2026-11-01 | [`9409617`](https://github.com/DieuveilleWebH3/aeropulse/commit/94096178ffa9652fbc72b23f23469c0cf77a462b) | Prepare the first release with the original changelog, release procedure and version-specific notes. |
| 2026-11-01 | [`53806b9`](https://github.com/DieuveilleWebH3/aeropulse/commit/53806b9628d7814ea4bf58db31c237ce974c1efc) | Merge [PR #7](https://github.com/DieuveilleWebH3/aeropulse/pull/7) — Release preparation for v0.1.0. |

### History notes

The release merge and the development line share the same release-preparation tree.
The tag includes PR #7. Sprint 2 continues from that preparation commit on the
development line. The tables count each project commit once across both histories.

A separate local branch commit, `e06f017` (2026-11-01), migrated TestClient to
httpx2 and updated testing documentation. Its commit is outside the release and
feature ancestry. The dependency change also landed with Aircraft persistence in
PR #4. Agent checkpoints and discarded local revisions are excluded from release
entries.
