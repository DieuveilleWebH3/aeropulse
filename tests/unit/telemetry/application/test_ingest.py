"""Application behavior without a database or Fleet aggregates."""

import ast
from dataclasses import replace
from datetime import UTC, datetime
from importlib.util import resolve_name
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

import aeropulse.telemetry
from aeropulse.telemetry.application.ingest import (
    EquipmentNotFound,
    EquipmentReferenceUnavailable,
    IngestTelemetryCommand,
    IngestTelemetryHandler,
)
from aeropulse.telemetry.domain import (
    InvalidTelemetryEquipmentId,
    InvalidTelemetryId,
    InvalidTelemetryMetric,
    InvalidTelemetryTimestamp,
    InvalidTelemetryUnit,
    InvalidTelemetryValue,
    TelemetryDomainError,
    TelemetrySample,
)
from aeropulse.telemetry.domain.repositories import StorageOutcome
from aeropulse.telemetry.infrastructure.persistence.ingestion import IngestionStorage
from aeropulse.telemetry.infrastructure.persistence.schema import EQUIPMENT_FK

COMMAND = IngestTelemetryCommand(
    uuid4(), uuid4(), " RPM ", 42.5, " rpm ", datetime(2026, 1, 1, tzinfo=UTC)
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("command", "failure"),
    [
        (replace(COMMAND, sample_id="bad"), InvalidTelemetryId),  # type: ignore[arg-type]
        (replace(COMMAND, equipment_id="bad"), InvalidTelemetryEquipmentId),  # type: ignore[arg-type]
        (replace(COMMAND, metric="?"), InvalidTelemetryMetric),
        (replace(COMMAND, value=float("nan")), InvalidTelemetryValue),
        (replace(COMMAND, unit=" "), InvalidTelemetryUnit),
        (replace(COMMAND, observed_at=datetime(2026, 1, 1)), InvalidTelemetryTimestamp),
    ],
)
async def test_validation_precedes_io(
    command: IngestTelemetryCommand, failure: type[TelemetryDomainError]
) -> None:
    lookup, storage = AsyncMock(), AsyncMock()
    with pytest.raises(failure) as raised:
        await IngestTelemetryHandler(lookup, storage).handle(command)
    assert type(raised.value) is failure
    lookup.exists.assert_not_called()
    storage.store.assert_not_called()


@pytest.mark.anyio
async def test_missing_reference_short_circuits_storage() -> None:
    lookup, storage = AsyncMock(), AsyncMock()
    lookup.exists.return_value = False
    with pytest.raises(EquipmentNotFound):
        await IngestTelemetryHandler(lookup, storage).handle(COMMAND)
    lookup.exists.assert_awaited_once_with(COMMAND.equipment_id)
    storage.store.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", list(StorageOutcome))
async def test_store_once_after_lookup(outcome: StorageOutcome) -> None:
    lookup, storage = AsyncMock(), AsyncMock()
    lookup.exists.return_value = True
    storage.store.return_value = outcome
    assert await IngestTelemetryHandler(lookup, storage).handle(COMMAND) is outcome
    lookup.exists.assert_awaited_once_with(COMMAND.equipment_id)
    storage.store.assert_awaited_once_with(
        TelemetrySample(
            COMMAND.sample_id, COMMAND.equipment_id, "rpm", 42.5, "rpm", COMMAND.observed_at
        )
    )


@pytest.mark.anyio
@pytest.mark.parametrize("lookup_fails", [True, False])
async def test_failure_is_propagated_once(lookup_fails: bool) -> None:
    lookup, storage = AsyncMock(), AsyncMock()
    failure = OSError("unavailable")
    lookup.exists.return_value = True
    if lookup_fails:
        lookup.exists.side_effect = failure
    else:
        storage.store.side_effect = failure
    with pytest.raises(OSError) as raised:
        await IngestTelemetryHandler(lookup, storage).handle(COMMAND)
    assert raised.value is failure
    lookup.exists.assert_awaited_once_with(COMMAND.equipment_id)
    assert storage.store.await_count == (0 if lookup_fails else 1)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("code", "constraint"),
    [
        ("23503", "unrelated"),
        ("23505", EQUIPMENT_FK),
        ("23503", None),
        (None, EQUIPMENT_FK),
        (None, None),
    ],
)
async def test_unrelated_integrity_errors_propagate(
    code: str | None, constraint: str | None
) -> None:
    class NativeError(Exception):
        sqlstate = code
        constraint_name = constraint

    original = Exception(f"23503 {EQUIPMENT_FK}")
    original.__cause__ = NativeError()
    failure = IntegrityError(None, None, original)
    storage = AsyncMock()
    storage.store.side_effect = failure
    sample = TelemetrySample(
        COMMAND.sample_id, COMMAND.equipment_id, "rpm", 42.5, "rpm", COMMAND.observed_at
    )
    with pytest.raises(IntegrityError) as raised:
        await IngestionStorage(storage).store(sample)
    assert raised.value is failure


class DriverError(Exception):
    def __init__(self, code: str | None, constraint: str | None) -> None:
        super().__init__("private driver details")
        self.sqlstate = code
        self.constraint_name = constraint


@pytest.mark.anyio
@pytest.mark.parametrize("depth", [0, 1, 2], ids=["direct", "cause", "nested"])
async def test_exact_equipment_fk_maps_without_disclosure(depth: int) -> None:
    original: Exception = DriverError("23503", EQUIPMENT_FK)
    for _ in range(depth):
        wrapper = DriverError("23503", None)
        wrapper.__cause__ = original
        original = wrapper
    storage = AsyncMock()
    storage.store.side_effect = IntegrityError(None, None, original)
    sample = TelemetrySample(
        COMMAND.sample_id, COMMAND.equipment_id, "rpm", 42.5, "rpm", COMMAND.observed_at
    )
    with pytest.raises(EquipmentReferenceUnavailable) as raised:
        await IngestionStorage(storage).store(sample)
    assert str(raised.value) == "Equipment reference lost during ingestion"
    assert raised.value.__suppress_context__
    storage.store.assert_awaited_once_with(sample)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "case", ["split", "implicit", "cycle", "wrong_code", "wrong_key", "deeper_code", "deeper_key"]
)
async def test_ambiguous_driver_errors_are_preserved(case: str) -> None:
    original = DriverError("23503", None)
    match = DriverError("23503", EQUIPMENT_FK)
    if case == "split":
        original.__cause__ = DriverError(None, EQUIPMENT_FK)
    elif case == "implicit":
        original.__context__ = match
    elif case == "cycle":
        original.__cause__ = original
    elif case in ("deeper_code", "deeper_key"):
        original = match
        original.__cause__ = (
            DriverError("23505", EQUIPMENT_FK)
            if case == "deeper_code"
            else DriverError("23503", "another_fk")
        )
    else:
        original = (
            DriverError("23505", None)
            if case == "wrong_code"
            else DriverError("23503", "another_fk")
        )
        original.__cause__ = match
    failure = IntegrityError(None, None, original)
    storage = AsyncMock()
    storage.store.side_effect = failure
    sample = TelemetrySample(
        COMMAND.sample_id, COMMAND.equipment_id, "rpm", 42.5, "rpm", COMMAND.observed_at
    )
    with pytest.raises(IntegrityError) as raised:
        await IngestionStorage(storage).store(sample)
    assert raised.value is failure


def test_inner_layers_only_import_standard_library_and_inner_modules() -> None:
    import sys

    root = Path(aeropulse.telemetry.__file__).parent
    for layer in ("domain", "application"):
        allowed = ["aeropulse.telemetry.domain"]
        if layer == "application":
            allowed.append("aeropulse.telemetry.application")
        for path in (root / layer).rglob("*.py"):
            package = ".".join(("aeropulse", "telemetry", *path.parent.relative_to(root).parts))
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    prefix = resolve_name("." * node.level + (node.module or ""), package)
                    names = [f"{prefix}.{alias.name}" for alias in node.names]
                else:
                    continue
                for name in names:
                    assert name.split(".")[0] in sys.stdlib_module_names or any(
                        name == module or name.startswith(module + ".") for module in allowed
                    ), (path, name)
