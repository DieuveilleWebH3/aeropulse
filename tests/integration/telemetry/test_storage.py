"""Integration contracts against real PostgreSQL transactions."""

import asyncio
import math
import os
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from aeropulse.fleet.infrastructure.persistence.equipment_repository import (
    SqlAlchemyEquipmentRepository,
)
from aeropulse.fleet.infrastructure.persistence.schema import aircraft_table, equipment_table
from aeropulse.ingestion import build_ingestion_handler
from aeropulse.settings import load_settings
from aeropulse.telemetry.application.ingest import (
    EquipmentNotFound,
    EquipmentReferenceUnavailable,
    IngestTelemetryCommand,
    IngestTelemetryHandler,
)
from aeropulse.telemetry.domain.repositories import (
    SampleIdentityConflict,
    StorageOutcome,
    TelemetrySampleRepository,
)
from aeropulse.telemetry.domain.sample import TelemetrySample
from aeropulse.telemetry.infrastructure.persistence.ingestion import IngestionStorage
from aeropulse.telemetry.infrastructure.persistence.repository import (
    SqlAlchemyTelemetrySampleRepository,
)
from aeropulse.telemetry.infrastructure.persistence.schema import telemetry_sample_table as samples

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.external_services,
    pytest.mark.skipif(
        os.getenv("AEROPULSE_RUN_EXTERNAL_SERVICE_TESTS") != "1",
        reason="enable PostgreSQL integration tests",
    ),
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class Fleet:
    sessions: async_sessionmaker[AsyncSession]
    sample: TelemetrySample
    second_id: UUID

    async def rows(self) -> list[dict[str, object]]:
        async with self.sessions() as reader:
            query = select(samples).where(
                samples.c.equipment_id.in_([self.sample.equipment_id, self.second_id])
            )
            return [dict(row) for row in (await reader.execute(query)).mappings()]


@pytest.fixture
async def fleet() -> AsyncIterator[Fleet]:
    engine = create_async_engine(load_settings().database_url.get_secret_value())
    aircraft, first, second = uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 27, 10, 0, 0, 123456, tzinfo=UTC)
    sample = TelemetrySample(uuid4(), first, " Oil_Temperature ", 87.123456789, " °C ", now)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                insert(aircraft_table).values(
                    id=aircraft,
                    registration=f"T-{aircraft.hex[:10].upper()}",
                    status="active",
                    created_at=now,
                )
            )
            for equipment in (first, second):
                await conn.execute(
                    insert(equipment_table).values(
                        id=equipment,
                        aircraft_id=aircraft,
                        equipment_type="ENGINE",
                        part_number="P1",
                        serial_number=equipment.hex,
                        created_at=now,
                    )
                )
        try:
            yield Fleet(async_sessionmaker(engine), sample, second)
        finally:
            async with engine.begin() as conn:
                await conn.execute(
                    delete(samples).where(samples.c.equipment_id.in_([first, second]))
                )
                await conn.execute(
                    delete(equipment_table).where(equipment_table.c.aircraft_id == aircraft)
                )
                await conn.execute(delete(aircraft_table).where(aircraft_table.c.id == aircraft))
    finally:
        await engine.dispose()


def repository(session: AsyncSession) -> TelemetrySampleRepository:
    return SqlAlchemyTelemetrySampleRepository(session)


async def test_exact_round_trip_replay_and_visibility(fleet: Fleet) -> None:
    sample = fleet.sample
    equivalent = replace(
        sample,
        metric=" OIL_TEMPERATURE ",
        unit="°C",
        observed_at=sample.observed_at.astimezone(timezone(timedelta(hours=2))),
    )
    version = text("SELECT xmin::text, ctid::text FROM telemetry_sample WHERE id=:id")
    async with fleet.sessions.begin() as writer:
        assert await repository(writer).store(sample) == StorageOutcome.INSERTED
        assert await fleet.rows() == []
        original = (await writer.execute(version, {"id": sample.id})).one()
        assert await repository(writer).store(equivalent) == StorageOutcome.REPLAYED
    async with fleet.sessions.begin() as retry:
        assert await repository(retry).store(equivalent) == StorageOutcome.REPLAYED
        assert (await retry.execute(version, {"id": sample.id})).one() == original
    assert await fleet.rows() == [asdict(sample)]


@pytest.mark.parametrize("via_handler", [False, True], ids=["repository", "ingestion"])
@pytest.mark.parametrize("field", ["equipment_id", "metric", "value", "unit", "observed_at"])
async def test_changed_payload_conflicts(fleet: Fleet, field: str, via_handler: bool) -> None:
    sample = fleet.sample
    changed = {
        "equipment_id": replace(sample, equipment_id=fleet.second_id),
        "metric": replace(sample, metric="rpm"),
        "value": replace(sample, value=math.nextafter(sample.value, math.inf)),
        "unit": replace(sample, unit="°c"),
        "observed_at": replace(sample, observed_at=sample.observed_at + timedelta(microseconds=1)),
    }[field]
    async with fleet.sessions.begin() as writer:
        await repository(writer).store(sample)
    with pytest.raises(SampleIdentityConflict) as error:
        async with fleet.sessions.begin() as retry:
            if via_handler:
                await build_ingestion_handler(retry).handle(command(changed))
            else:
                await repository(retry).store(changed)
    for value in asdict(sample).values():
        assert str(value) not in str(error.value)
    assert await fleet.rows() == [asdict(sample)]


async def test_rollback_releases_id_and_distinct_ids_coexist(fleet: Fleet) -> None:
    sample = replace(fleet.sample, value=0.0)
    other = replace(sample, id=uuid4())
    async with fleet.sessions() as writer:
        await repository(writer).store(sample)
        await writer.rollback()
    assert await fleet.rows() == []
    async with fleet.sessions.begin() as retry:
        assert await repository(retry).store(sample) == StorageOutcome.INSERTED
        assert await repository(retry).store(replace(sample, value=-0.0)) == StorageOutcome.REPLAYED
        assert await repository(retry).store(other) == StorageOutcome.INSERTED
    assert {row["id"] for row in await fleet.rows()} == {sample.id, other.id}


@pytest.mark.parametrize("case", ["replay", "conflict", "rollback"])
async def test_concurrent_claims(fleet: Fleet, case: str) -> None:
    sample = fleet.sample
    contender = sample if case == "replay" else replace(sample, value=92.0)
    async with asyncio.timeout(10), fleet.sessions() as first, fleet.sessions() as second:
        assert await repository(first).store(sample) == StorageOutcome.INSERTED
        pid = await second.scalar(text("SELECT pg_backend_pid()"))
        task = asyncio.create_task(repository(second).store(contender))
        try:
            # Release the winner only after PostgreSQL confirms the second writer is blocked.
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not await first.scalar(blocked, {"pid": pid}):
                assert not task.done()
            if case == "rollback":
                await first.rollback()
                assert await task == StorageOutcome.INSERTED
            else:
                await first.commit()
                if case == "conflict":
                    with pytest.raises(SampleIdentityConflict):
                        await task
                else:
                    assert await task == StorageOutcome.REPLAYED
            await second.commit()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert await fleet.rows() == [asdict(contender if case == "rollback" else sample)]


async def test_reference_failure_rollback_and_restricted_deletion(fleet: Fleet) -> None:
    sample = fleet.sample
    with pytest.raises(IntegrityError) as error:
        async with fleet.sessions.begin() as writer:
            await repository(writer).store(replace(sample, equipment_id=uuid4()))
    assert getattr(error.value.orig, "sqlstate", None) == "23503"
    async with fleet.sessions.begin() as retry:
        assert await repository(retry).store(sample) == StorageOutcome.INSERTED
    with pytest.raises(IntegrityError) as error:
        async with fleet.sessions.begin() as writer:
            await writer.execute(
                delete(equipment_table).where(equipment_table.c.id == sample.equipment_id)
            )
    assert getattr(error.value.orig, "sqlstate", None) == "23001"
    assert await fleet.rows() == [asdict(sample)]


@pytest.mark.parametrize(
    ("field", "bad", "code"),
    [
        *(
            (name, None, "23502")
            for name in ("id", "equipment_id", "metric", "unit", "value", "observed_at")
        ),
        *(("metric", v, "23514") for v in ("", "UPPER", "1x", "oil temp", "a-b")),
        *(("unit", v, "23514") for v in ("", " ", "a\nb", "x\x7f")),
        *(("value", v, "23514") for v in (math.nan, math.inf, -math.inf)),
        ("metric", "a" * 65, "22001"),
        ("unit", "x" * 25, "22001"),
    ],
)
async def test_database_guards(fleet: Fleet, field: str, bad: object, code: str) -> None:
    fields = asdict(fleet.sample)
    fields[field] = bad
    with pytest.raises(DBAPIError) as error:
        async with fleet.sessions.begin() as writer:
            await writer.execute(insert(samples).values(**fields))
    assert getattr(error.value.orig, "sqlstate", None) == code


async def test_named_constraints(fleet: Fleet) -> None:
    async with fleet.sessions() as reader:
        result = await reader.execute(
            text(
                "SELECT conname, confdeltype::text FROM pg_constraint WHERE conrelid='telemetry_sample'::regclass"
            )
        )
        constraints = {row[0]: row[1] for row in result}
    assert constraints["fk_telemetry_sample_equipment_id_equipment"] == "r"
    assert {
        "pk_telemetry_sample",
        "ck_telemetry_sample_metric",
        "ck_telemetry_sample_value",
        "ck_telemetry_sample_unit",
        "ck_telemetry_sample_observed_at",
    } <= constraints.keys()


def command(sample: TelemetrySample) -> IngestTelemetryCommand:
    return IngestTelemetryCommand(
        sample.id, sample.equipment_id, sample.metric, sample.value, sample.unit, sample.observed_at
    )


async def test_ingestion_replay_and_missing_precedence(fleet: Fleet) -> None:
    sample = fleet.sample
    request = command(sample)
    async with fleet.sessions.begin() as writer:
        assert await build_ingestion_handler(writer).handle(request) == StorageOutcome.INSERTED
        assert await fleet.rows() == []
    assert await fleet.rows() == [asdict(sample)]
    retry = replace(
        request,
        metric=" OIL_TEMPERATURE ",
        unit=" °C ",
        observed_at=sample.observed_at.astimezone(timezone(timedelta(hours=3))),
    )
    async with fleet.sessions.begin() as writer:
        assert await build_ingestion_handler(writer).handle(retry) == StorageOutcome.REPLAYED
    with pytest.raises(EquipmentNotFound):
        async with fleet.sessions.begin() as writer:
            await build_ingestion_handler(writer).handle(replace(request, equipment_id=uuid4()))
    assert await fleet.rows() == [asdict(sample)]
    async with fleet.sessions() as reader:
        assert await SqlAlchemyEquipmentRepository(reader).exists(sample.equipment_id)


async def test_commit_rejection_rolls_back_provisional_insert(fleet: Fleet) -> None:
    # A transaction-local constraint forces a real failure at commit without
    # changing production tables or relying on a connection timeout.
    async with fleet.sessions() as writer:
        await writer.execute(
            text(
                "CREATE TEMP TABLE commit_probe ("
                "id integer UNIQUE DEFERRABLE INITIALLY DEFERRED"
                ") ON COMMIT DROP"
            )
        )
        outcome = await build_ingestion_handler(writer).handle(command(fleet.sample))
        assert outcome == StorageOutcome.INSERTED
        await writer.execute(text("INSERT INTO commit_probe VALUES (1), (1)"))
        with pytest.raises(IntegrityError) as error:
            await writer.commit()
        assert getattr(error.value.orig, "sqlstate", None) == "23505"
        await writer.rollback()

        assert await fleet.rows() == []
        # The same session must accept the original ID in a fresh transaction.
        async with writer.begin():
            retry = await build_ingestion_handler(writer).handle(command(fleet.sample))
            assert retry == StorageOutcome.INSERTED

    assert await fleet.rows() == [asdict(fleet.sample)]


async def test_ingestion_shares_caller_session_and_rollback(fleet: Fleet) -> None:
    sample = fleet.sample
    async with fleet.sessions() as writer:
        handler = build_ingestion_handler(writer)
        assert await handler.handle(command(sample)) == StorageOutcome.INSERTED
        assert (
            await writer.scalar(select(samples.c.id).where(samples.c.id == sample.id)) == sample.id
        )
        await writer.rollback()
    assert await fleet.rows() == []
    # Recreate the fixture Equipment in a transaction invisible to another connection.
    target = equipment_table.c.id == sample.equipment_id
    async with fleet.sessions.begin() as writer:
        row = (
            (await writer.execute(delete(equipment_table).where(target).returning(equipment_table)))
            .mappings()
            .one()
        )
    async with fleet.sessions.begin() as writer:
        await writer.execute(insert(equipment_table).values(**dict(row)))
        assert (
            await build_ingestion_handler(writer).handle(command(sample)) == StorageOutcome.INSERTED
        )
        async with fleet.sessions() as reader:
            assert await reader.scalar(select(equipment_table.c.id).where(target)) is None
        assert await fleet.rows() == []
    async with fleet.sessions() as reader:
        assert (
            await reader.scalar(select(equipment_table.c.id).where(target)) == sample.equipment_id
        )
    assert await fleet.rows() == [asdict(sample)]


async def test_ingestion_after_retirement_has_no_cutoff(fleet: Fleet) -> None:
    retired = fleet.sample.observed_at + timedelta(days=1)
    async with fleet.sessions.begin() as writer:
        aircraft = await writer.scalar(
            select(equipment_table.c.aircraft_id).where(
                equipment_table.c.id == fleet.sample.equipment_id
            )
        )
        await writer.execute(
            update(aircraft_table)
            .where(aircraft_table.c.id == aircraft)
            .values(status="retired", retired_at=retired)
        )
    readings = [
        replace(fleet.sample, id=uuid4(), observed_at=retired + timedelta(microseconds=i))
        for i in (-1, 0, 1)
    ]
    async with fleet.sessions.begin() as writer:
        handler = build_ingestion_handler(writer)
        for reading in readings:
            assert await handler.handle(command(reading)) == StorageOutcome.INSERTED
    async with fleet.sessions.begin() as writer:
        assert (
            await build_ingestion_handler(writer).handle(command(readings[-1]))
            == StorageOutcome.REPLAYED
        )
        assert (
            await writer.scalar(
                select(aircraft_table.c.status).where(aircraft_table.c.id == aircraft)
            )
            == "retired"
        )
    assert {row["observed_at"] for row in await fleet.rows()} == {r.observed_at for r in readings}


async def test_deletion_commits_between_lookup_and_insert(fleet: Fleet) -> None:
    sample = fleet.sample
    async with asyncio.timeout(10), fleet.sessions() as writer:
        lookup = SqlAlchemyEquipmentRepository(writer)

        class DeleteAfterLookup:
            async def exists(self, equipment_id: UUID) -> bool:
                assert await lookup.exists(equipment_id)
                async with fleet.sessions.begin() as other:
                    await other.execute(
                        delete(equipment_table).where(equipment_table.c.id == equipment_id)
                    )
                return True

        handler = IngestTelemetryHandler(
            DeleteAfterLookup(), IngestionStorage(SqlAlchemyTelemetrySampleRepository(writer))
        )
        with pytest.raises(EquipmentReferenceUnavailable) as failure:
            async with writer.begin():
                await handler.handle(command(sample))
        assert not writer.in_transaction()
        assert await writer.scalar(select(1)) == 1
    assert str(failure.value) == "Equipment reference lost during ingestion"
    assert await fleet.rows() == []


async def test_ingestion_commit_blocks_competing_delete(fleet: Fleet) -> None:
    sample = fleet.sample
    async with asyncio.timeout(10), fleet.sessions() as writer, fleet.sessions() as other:
        assert (
            await build_ingestion_handler(writer).handle(command(sample)) == StorageOutcome.INSERTED
        )
        pid = await other.scalar(text("SELECT pg_backend_pid()"))
        task = asyncio.create_task(
            other.execute(
                delete(equipment_table).where(equipment_table.c.id == sample.equipment_id)
            )
        )
        try:
            blocked = text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))")
            while not await writer.scalar(blocked, {"pid": pid}):
                assert not task.done()
            await writer.commit()
            with pytest.raises(IntegrityError) as failure:
                await task
            assert getattr(failure.value.orig, "sqlstate", None) == "23001"
            await other.rollback()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    async with fleet.sessions() as reader:
        assert await SqlAlchemyEquipmentRepository(reader).exists(sample.equipment_id)
    assert await fleet.rows() == [asdict(sample)]
