"""Compose both bounded contexts at the application root."""

from sqlalchemy.ext.asyncio import AsyncSession

from aeropulse.fleet.infrastructure.persistence.equipment_repository import (
    SqlAlchemyEquipmentRepository,
)
from aeropulse.telemetry.application.ingest import IngestTelemetryHandler
from aeropulse.telemetry.infrastructure.persistence.ingestion import IngestionStorage
from aeropulse.telemetry.infrastructure.persistence.repository import (
    SqlAlchemyTelemetrySampleRepository,
)


def build_ingestion_handler(session: AsyncSession) -> IngestTelemetryHandler:
    """Bind lookup and persistence to the same caller-owned session."""
    return IngestTelemetryHandler(
        SqlAlchemyEquipmentRepository(session),
        IngestionStorage(SqlAlchemyTelemetrySampleRepository(session)),
    )
