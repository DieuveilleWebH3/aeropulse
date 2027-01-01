"""PostgreSQL-backed HTTP acceptance tests for telemetry ingestion."""

import asyncio
import json
import math
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from httpx2 import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, event, func, insert, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session, SessionTransaction

from aeropulse.api.app import create_app
from aeropulse.fleet.infrastructure.persistence.equipment_repository import (
    SqlAlchemyEquipmentRepository,
)
from aeropulse.fleet.infrastructure.persistence.schema import aircraft_table, equipment_table
from aeropulse.settings import Environment, load_settings
from aeropulse.telemetry.domain.repositories import StorageOutcome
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
        reason="enable PostgreSQL and Redis integration tests",
    ),
]
SAMPLE_PATH = "/api/v1/telemetry/samples"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class ApiResources:
    """Supply one real PostgreSQL session to each HTTP operation."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions
        self.commit_rejections_remaining = 0

    def create_database_session(self) -> AsyncSession:
        session = self.sessions()
        if self.commit_rejections_remaining:
            self.commit_rejections_remaining -= 1
            _force_deferred_commit_rejection(session)
        return session

    async def is_ready(self) -> bool:
        return True

    async def close(self) -> None:
        return None


def _force_deferred_commit_rejection(session: AsyncSession) -> None:
    """Use a transaction-local deferred constraint to make PostgreSQL reject commit."""

    def create_constraint(
        sync_session: Session,
        transaction: SessionTransaction,
        connection: Connection,
    ) -> None:
        del sync_session, transaction
        connection.execute(
            text(
                "CREATE TEMP TABLE telemetry_commit_probe ("
                "id integer, "
                "CONSTRAINT uq_telemetry_commit_probe UNIQUE (id) "
                "DEFERRABLE INITIALLY DEFERRED"
                ") ON COMMIT DROP"
            )
        )

    def violate_constraint(sync_session: Session) -> None:
        sync_session.execute(text("INSERT INTO telemetry_commit_probe (id) VALUES (1), (1)"))

    event.listen(session.sync_session, "after_begin", create_constraint)
    event.listen(session.sync_session, "before_commit", violate_constraint)


@dataclass
class TelemetryApi:
    client: AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    resources: ApiResources
    equipment_id: UUID
    second_equipment_id: UUID
    aircraft_id: UUID

    def payload(
        self,
        *,
        sample_id: UUID | None = None,
        equipment_id: UUID | None = None,
        metric: str = " Oil_Temperature ",
        value: float = 82.5,
        unit: str = " °C ",
        observed_at: str = "2027-01-01T10:00:00.123456Z",
    ) -> dict[str, object]:
        return {
            "sample_id": str(sample_id or uuid4()),
            "equipment_id": str(equipment_id or self.equipment_id),
            "metric": metric,
            "value": value,
            "unit": unit,
            "observed_at": observed_at,
        }

    async def post(self, payload: dict[str, object]) -> Response:
        return await self.client.post(
            SAMPLE_PATH,
            content=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )


@pytest.fixture
async def telemetry_api() -> AsyncIterator[TelemetryApi]:
    settings = load_settings().model_copy(update={"environment": Environment.TEST, "debug": False})
    engine = create_async_engine(settings.database_url.get_secret_value())
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    resources = ApiResources(sessions)
    aircraft_id, equipment_id, second_equipment_id = uuid4(), uuid4(), uuid4()
    now = datetime(2027, 1, 1, 10, 0, 0, tzinfo=UTC)
    equipment_ids = (equipment_id, second_equipment_id)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                insert(aircraft_table).values(
                    id=aircraft_id,
                    registration=f"T-{aircraft_id.hex[:10].upper()}",
                    status="active",
                    created_at=now,
                )
            )
            for item_id in equipment_ids:
                await connection.execute(
                    insert(equipment_table).values(
                        id=item_id,
                        aircraft_id=aircraft_id,
                        equipment_type="ENGINE",
                        part_number=f"P-{item_id.hex[:10]}",
                        serial_number=item_id.hex,
                        created_at=now,
                    )
                )

        app = create_app(settings, runtime_resources_factory=lambda _: resources)
        app.state.runtime_resources = resources
        client = AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        )
        try:
            yield TelemetryApi(
                client=client,
                sessions=sessions,
                resources=resources,
                equipment_id=equipment_id,
                second_equipment_id=second_equipment_id,
                aircraft_id=aircraft_id,
            )
        finally:
            await client.aclose()
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                delete(samples).where(samples.c.equipment_id.in_(equipment_ids))
            )
            await connection.execute(
                delete(equipment_table).where(equipment_table.c.id.in_(equipment_ids))
            )
            await connection.execute(
                delete(aircraft_table).where(aircraft_table.c.id == aircraft_id)
            )
        await engine.dispose()


async def _sample_rows(api: TelemetryApi, sample_id: UUID) -> list[dict[str, object]]:
    async with api.sessions() as reader:
        result = await reader.execute(select(samples).where(samples.c.id == sample_id))
        return [dict(row) for row in result.mappings()]


async def test_http_insert_replay_and_distinct_id_persist_canonical_fields(
    telemetry_api: TelemetryApi,
) -> None:
    sample_id = uuid4()
    first = await telemetry_api.post(telemetry_api.payload(sample_id=sample_id))
    assert first.status_code == 201
    assert first.json() == {"sample_id": str(sample_id), "outcome": "inserted"}

    replay = await telemetry_api.post(
        telemetry_api.payload(
            sample_id=sample_id,
            metric="oil_temperature",
            unit="°C",
            observed_at="2027-01-01T11:00:00.123456+01:00",
        )
    )
    assert replay.status_code == 200
    assert replay.json() == {"sample_id": str(sample_id), "outcome": "replayed"}

    rows = await _sample_rows(telemetry_api, sample_id)
    assert rows == [
        {
            "id": sample_id,
            "equipment_id": telemetry_api.equipment_id,
            "metric": "oil_temperature",
            "value": 82.5,
            "unit": "°C",
            "observed_at": datetime(2027, 1, 1, 10, 0, 0, 123456, tzinfo=UTC),
        }
    ]

    distinct_id = uuid4()
    distinct = await telemetry_api.post(
        telemetry_api.payload(sample_id=distinct_id, metric="oil_temperature", unit="°C")
    )
    assert distinct.status_code == 201
    async with telemetry_api.sessions() as reader:
        count = await reader.scalar(
            select(func.count())
            .select_from(samples)
            .where(samples.c.equipment_id == telemetry_api.equipment_id)
        )
    assert count == 2


@pytest.fixture
def port_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the real lookup and write in order, even when either raises."""
    calls: list[str] = []
    lookup = SqlAlchemyEquipmentRepository.exists
    store = SqlAlchemyTelemetrySampleRepository.store

    async def record_lookup(repository: SqlAlchemyEquipmentRepository, equipment_id: UUID) -> bool:
        calls.append("lookup")
        return await lookup(repository, equipment_id)

    async def record_store(
        repository: SqlAlchemyTelemetrySampleRepository, sample: TelemetrySample
    ) -> StorageOutcome:
        calls.append("store")
        return await store(repository, sample)

    monkeypatch.setattr(SqlAlchemyEquipmentRepository, "exists", record_lookup)
    monkeypatch.setattr(SqlAlchemyTelemetrySampleRepository, "store", record_store)
    return calls


async def test_each_changed_canonical_field_conflicts_and_missing_reference_precedence(
    port_calls: list[str],
    telemetry_api: TelemetryApi,
) -> None:
    sample_id = uuid4()
    original = telemetry_api.payload(sample_id=sample_id)
    created = await telemetry_api.post(original)
    assert created.status_code == 201

    assert port_calls == ["lookup", "store"]
    winner = await _sample_rows(telemetry_api, sample_id)
    assert len(winner) == 1
    changed_payloads = [
        telemetry_api.payload(sample_id=sample_id, equipment_id=telemetry_api.second_equipment_id),
        telemetry_api.payload(sample_id=sample_id, metric="rpm"),
        telemetry_api.payload(
            sample_id=sample_id,
            value=math.nextafter(82.5, math.inf),
        ),
        telemetry_api.payload(sample_id=sample_id, unit="°c"),
        telemetry_api.payload(
            sample_id=sample_id,
            observed_at="2027-01-01T10:00:00.123457Z",
        ),
    ]
    for changed in changed_payloads:
        port_calls.clear()
        response = await telemetry_api.post(changed)
        assert port_calls == ["lookup", "store"]
        assert await _sample_rows(telemetry_api, sample_id) == winner
        assert response.status_code == 409
        assert response.json() == {
            "error": {
                "code": "sample_identity_conflict",
                "message": "Sample ID already used for a different measurement.",
                "field": "sample_id",
            }
        }

    port_calls.clear()
    invalid_metric = await telemetry_api.post(
        telemetry_api.payload(
            sample_id=sample_id,
            equipment_id=uuid4(),
            metric=" ",
        )
    )
    assert port_calls == []
    assert invalid_metric.status_code == 422
    assert invalid_metric.json()["error"]["code"] == "invalid_telemetry_sample"

    missing = await telemetry_api.post(
        telemetry_api.payload(sample_id=sample_id, equipment_id=uuid4(), metric="rpm")
    )
    assert port_calls == ["lookup"]
    assert missing.status_code == 404
    assert missing.json() == {
        "error": {
            "code": "equipment_not_found",
            "message": "Equipment not found.",
            "field": "equipment_id",
        }
    }
    assert await _sample_rows(telemetry_api, sample_id) == [
        {
            "id": sample_id,
            "equipment_id": telemetry_api.equipment_id,
            "metric": "oil_temperature",
            "value": 82.5,
            "unit": "°C",
            "observed_at": datetime(2027, 1, 1, 10, 0, 0, 123456, tzinfo=UTC),
        }
    ]


async def test_reference_loss_and_retired_aircraft_behavior_are_http_visible(
    port_calls: list[str],
    telemetry_api: TelemetryApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_exists = SqlAlchemyEquipmentRepository.exists
    deleting_equipment = telemetry_api.second_equipment_id

    async def remove_reference_after_lookup(
        repository: SqlAlchemyEquipmentRepository,
        equipment_id: UUID,
    ) -> bool:
        exists = await original_exists(repository, equipment_id)
        if equipment_id == deleting_equipment and exists:
            async with telemetry_api.sessions.begin() as deleter:
                await deleter.execute(
                    delete(equipment_table).where(equipment_table.c.id == equipment_id)
                )
        return exists

    monkeypatch.setattr(SqlAlchemyEquipmentRepository, "exists", remove_reference_after_lookup)
    lost_id = uuid4()
    race = await telemetry_api.post(
        telemetry_api.payload(equipment_id=deleting_equipment, sample_id=lost_id)
    )
    assert port_calls == ["lookup", "store"]
    assert await _sample_rows(telemetry_api, lost_id) == []
    assert race.status_code == 409
    assert race.json() == {
        "error": {
            "code": "equipment_reference_unavailable",
            "message": "Equipment reference changed during ingestion.",
            "field": "equipment_id",
        }
    }
    monkeypatch.setattr(SqlAlchemyEquipmentRepository, "exists", original_exists)

    retired_at = datetime(2027, 1, 2, 0, 0, 0, tzinfo=UTC)
    async with telemetry_api.sessions.begin() as editor:
        await editor.execute(
            update(aircraft_table)
            .where(aircraft_table.c.id == telemetry_api.aircraft_id)
            .values(status="retired", retired_at=retired_at)
        )

    for sample_time in (
        "2027-01-01T23:59:59.999999Z",
        "2027-01-02T00:00:00Z",
        "2027-01-02T00:00:00.000001Z",
    ):
        port_calls.clear()
        response = await telemetry_api.post(telemetry_api.payload(observed_at=sample_time))
        assert port_calls == ["lookup", "store"]
        assert response.status_code == 201


async def test_lookup_outage_and_unrelated_foreign_key_metadata_return_500_without_success(
    port_calls: list[str],
    telemetry_api: TelemetryApi,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_exists = SqlAlchemyEquipmentRepository.exists

    async def lookup_outage(
        repository: SqlAlchemyEquipmentRepository,
        equipment_id: UUID,
    ) -> bool:
        del repository, equipment_id
        port_calls.append("lookup")
        raise RuntimeError("lookup driver sentinel")

    monkeypatch.setattr(SqlAlchemyEquipmentRepository, "exists", lookup_outage)
    sample_id = uuid4()
    payload = telemetry_api.payload(sample_id=sample_id)
    lookup_response = await telemetry_api.post(payload)
    assert port_calls == ["lookup"]
    assert await _sample_rows(telemetry_api, sample_id) == []
    assert lookup_response.status_code == 500
    assert lookup_response.json() == {
        "error": {
            "code": "telemetry_ingestion_failed",
            "message": "Telemetry ingestion failed.",
            "field": None,
        }
    }
    monkeypatch.setattr(SqlAlchemyEquipmentRepository, "exists", original_exists)

    async def unrelated_fk(
        repository: SqlAlchemyTelemetrySampleRepository,
        sample: TelemetrySample,
    ) -> StorageOutcome:
        del repository, sample

        port_calls.append("store")

        class UnrelatedForeignKeyError(Exception):
            sqlstate = "23503"
            constraint_name = "fk_unrelated_table"

        raise IntegrityError("hidden SQL", {}, UnrelatedForeignKeyError())

    monkeypatch.setattr(SqlAlchemyTelemetrySampleRepository, "store", unrelated_fk)
    port_calls.clear()
    unrelated_response = await telemetry_api.post(payload)
    assert port_calls == ["lookup", "store"]
    assert await _sample_rows(telemetry_api, sample_id) == []
    assert unrelated_response.status_code == 500
    assert unrelated_response.json()["error"]["code"] == "telemetry_ingestion_failed"
    assert "lookup driver sentinel" not in lookup_response.text
    assert "hidden SQL" not in unrelated_response.text


@pytest.fixture
def cleanup_events(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Observe completion of real session operations before opening a reader."""
    events: list[str] = []
    rollback = AsyncSession.rollback
    close = AsyncSession.close

    async def record_rollback(session: AsyncSession) -> None:
        await rollback(session)
        assert not session.in_transaction()
        events.append("rollback")

    async def record_close(session: AsyncSession) -> None:
        await close(session)
        events.append("close")

    monkeypatch.setattr(AsyncSession, "rollback", record_rollback)
    monkeypatch.setattr(AsyncSession, "close", record_close)
    return events


async def test_real_commit_rejection_is_rolled_back_and_original_id_can_be_retried(
    cleanup_events: list[str],
    telemetry_api: TelemetryApi,
) -> None:
    sample_id = uuid4()
    cleanup_events.clear()
    telemetry_api.resources.commit_rejections_remaining = 1
    rejected = await telemetry_api.post(telemetry_api.payload(sample_id=sample_id))
    assert cleanup_events == ["rollback", "close"]
    assert rejected.status_code == 500
    assert rejected.json()["error"]["code"] == "telemetry_ingestion_failed"
    assert await _sample_rows(telemetry_api, sample_id) == []

    retry = await telemetry_api.post(telemetry_api.payload(sample_id=sample_id))
    assert retry.status_code == 201
    assert retry.json() == {"sample_id": str(sample_id), "outcome": "inserted"}
    assert len(await _sample_rows(telemetry_api, sample_id)) == 1


async def test_failed_replay_transaction_exit_returns_500_and_preserves_winner(
    cleanup_events: list[str],
    telemetry_api: TelemetryApi,
) -> None:
    sample_id = uuid4()
    first = await telemetry_api.post(telemetry_api.payload(sample_id=sample_id))
    assert first.status_code == 201
    original = await _sample_rows(telemetry_api, sample_id)

    cleanup_events.clear()
    telemetry_api.resources.commit_rejections_remaining = 1
    failed_replay = await telemetry_api.post(
        telemetry_api.payload(
            sample_id=sample_id,
            metric="oil_temperature",
            unit="°C",
            observed_at="2027-01-01T11:00:00.123456+01:00",
        )
    )
    assert cleanup_events == ["rollback", "close"]
    assert failed_replay.status_code == 500
    assert failed_replay.json()["error"]["code"] == "telemetry_ingestion_failed"
    assert await _sample_rows(telemetry_api, sample_id) == original


@pytest.mark.parametrize(
    "conflicting", [False, True], ids=["same-measurement", "different-measurement"]
)
async def test_concurrent_http_requests_resolve_through_postgresql_uniqueness(
    telemetry_api: TelemetryApi,
    conflicting: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample_id = uuid4()
    first_payload = telemetry_api.payload(sample_id=sample_id)
    second_payload = (
        telemetry_api.payload(sample_id=sample_id, value=82.6)
        if conflicting
        else telemetry_api.payload(
            sample_id=sample_id,
            metric="oil_temperature",
            unit="°C",
            observed_at="2027-01-01T11:00:00.123456+01:00",
        )
    )
    gate = asyncio.Barrier(2)
    store = SqlAlchemyTelemetrySampleRepository.store

    async def synchronized_store(
        repository: SqlAlchemyTelemetrySampleRepository, sample: TelemetrySample
    ) -> StorageOutcome:
        # Both transactions have completed their equipment lookup before either writes.
        await gate.wait()
        return await store(repository, sample)

    monkeypatch.setattr(SqlAlchemyTelemetrySampleRepository, "store", synchronized_store)
    async with asyncio.timeout(15):
        first, second = await asyncio.gather(
            telemetry_api.post(first_payload),
            telemetry_api.post(second_payload),
        )
    winner, other = (first, second) if first.status_code == 201 else (second, first)
    assert winner.status_code == 201
    assert winner.json() == {"sample_id": str(sample_id), "outcome": "inserted"}
    if conflicting:
        assert other.status_code == 409
        assert other.json()["error"]["code"] == "sample_identity_conflict"
    else:
        assert other.status_code == 200
        assert other.json() == {"sample_id": str(sample_id), "outcome": "replayed"}

    winner_payload = first_payload if winner is first else second_payload
    assert await _sample_rows(telemetry_api, sample_id) == [
        {
            "id": sample_id,
            "equipment_id": telemetry_api.equipment_id,
            "metric": "oil_temperature",
            "value": winner_payload["value"],
            "unit": "°C",
            "observed_at": datetime(2027, 1, 1, 10, 0, 0, 123456, tzinfo=UTC),
        }
    ]
