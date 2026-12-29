"""Storage contract for validated producer measurements."""

from enum import StrEnum
from typing import Protocol

from aeropulse.telemetry.domain.sample import TelemetrySample


class StorageOutcome(StrEnum):
    INSERTED = "inserted"
    REPLAYED = "replayed"


class SampleIdentityConflict(Exception):
    """The producer reused a sample ID for a different measurement."""


class TelemetrySampleRepository(Protocol):
    async def store(self, sample: TelemetrySample) -> StorageOutcome:
        """Store or replay within the caller's transaction, raising on identity conflict."""
        ...
