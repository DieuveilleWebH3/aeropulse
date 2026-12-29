"""Ingest one producer measurement in a caller-owned transaction."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from aeropulse.telemetry.domain.repositories import StorageOutcome, TelemetrySampleRepository
from aeropulse.telemetry.domain.sample import TelemetrySample


@dataclass(frozen=True, slots=True, repr=False)
class IngestTelemetryCommand:
    sample_id: UUID
    equipment_id: UUID
    metric: str
    value: float
    unit: str
    observed_at: datetime


class EquipmentReferenceLookup(Protocol):
    async def exists(self, equipment_id: UUID) -> bool:
        """Determine whether the equipment exists in the current transaction."""
        ...


class EquipmentNotFound(Exception):
    """The requested equipment was absent at lookup time."""


class EquipmentReferenceUnavailable(Exception):
    """A previously visible reference was lost during insertion."""


class IngestTelemetryHandler:
    def __init__(
        self, lookup: EquipmentReferenceLookup, repository: TelemetrySampleRepository
    ) -> None:
        self._lookup = lookup
        self._repository = repository

    async def handle(self, command: IngestTelemetryCommand) -> StorageOutcome:
        """Return a provisional outcome. The caller commits or rolls back."""
        sample = TelemetrySample(
            id=command.sample_id,
            equipment_id=command.equipment_id,
            metric=command.metric,
            value=command.value,
            unit=command.unit,
            observed_at=command.observed_at,
        )
        if not await self._lookup.exists(sample.equipment_id):
            raise EquipmentNotFound("Equipment does not exist")
        return await self._repository.store(sample)
