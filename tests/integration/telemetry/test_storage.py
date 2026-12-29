"""Integration contracts against real PostgreSQL transactions."""

import asyncio
import math
import os
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from aeropulse.fleet.infrastructure.persistence.schema import aircraft_table, equipment_table
from aeropulse.settings import load_settings
from aeropulse.telemetry.domain.repositories import (
    SampleIdentityConflict,
    StorageOutcome,
    TelemetrySampleRepository,
)
from aeropulse.telemetry.domain.sample import TelemetrySample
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


@pytest.mark.parametrize("field", ["equipment_id", "metric", "value", "unit", "observed_at"])
async def test_changed_payload_conflicts(fleet: Fleet, field: str) -> None:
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
