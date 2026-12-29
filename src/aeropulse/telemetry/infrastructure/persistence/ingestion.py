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
            # SQLAlchemy's asyncpg adapter chains the native PostgreSQL error.
            native = getattr(exc.orig, "__cause__", None)
            if (
                getattr(native, "sqlstate", None) == "23503"
                and getattr(native, "constraint_name", None) == EQUIPMENT_FK
            ):
                raise EquipmentReferenceUnavailable(
                    "Equipment reference lost during ingestion"
                ) from None
            raise
