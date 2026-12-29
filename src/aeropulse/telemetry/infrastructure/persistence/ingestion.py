"""Translate the reference race only for the ingestion use case."""

from sqlalchemy.exc import IntegrityError

from aeropulse.telemetry.application.ingest import EquipmentReferenceUnavailable
from aeropulse.telemetry.domain.repositories import StorageOutcome
from aeropulse.telemetry.domain.sample import TelemetrySample
from aeropulse.telemetry.infrastructure.persistence.repository import (
    SqlAlchemyTelemetrySampleRepository,
)
from aeropulse.telemetry.infrastructure.persistence.schema import EQUIPMENT_FK


class IngestionStorage:
    def __init__(self, repository: SqlAlchemyTelemetrySampleRepository) -> None:
        self._repository = repository

    async def store(self, sample: TelemetrySample) -> StorageOutcome:
        try:
            return await self._repository.store(sample)
        except IntegrityError as exc:
            if _is_equipment_reference_failure(exc.orig):
                raise EquipmentReferenceUnavailable(
                    "Equipment reference lost during ingestion"
                ) from None
            raise


def _is_equipment_reference_failure(error: BaseException | None) -> bool:
    """Require one exact match and no conflicting identifiers in the explicit cause chain."""
    matched = False
    seen: set[int] = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        code = getattr(error, "sqlstate", None)
        constraint = getattr(error, "constraint_name", None)
        # A wrapper may omit metadata. Never override contradictory identifiers.
        if code not in (None, "23503") or constraint not in (None, EQUIPMENT_FK):
            return False
        if code == "23503" and constraint == EQUIPMENT_FK:
            matched = True
        error = error.__cause__
    return matched
