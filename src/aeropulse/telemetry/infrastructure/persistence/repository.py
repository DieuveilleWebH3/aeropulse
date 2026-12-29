"""Idempotent sample storage under PostgreSQL READ COMMITTED."""

from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from aeropulse.telemetry.domain.repositories import SampleIdentityConflict, StorageOutcome
from aeropulse.telemetry.domain.sample import TelemetrySample
from aeropulse.telemetry.infrastructure.persistence.schema import telemetry_sample_table as samples


class SqlAlchemyTelemetrySampleRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def store(self, sample: TelemetrySample) -> StorageOutcome:
        """Keep the original row immutable and leave commit or rollback to the caller."""
        fields = asdict(sample)
        statement = (
            insert(samples)
            .values(**fields)
            .on_conflict_do_nothing(index_elements=[samples.c.id])
            .returning(samples.c.id)
        )
        if await self._session.scalar(statement) is not None:
            return StorageOutcome.INSERTED

        # A concurrent winner may only be visible in a fresh statement snapshot.
        result = await self._session.execute(select(samples).where(samples.c.id == sample.id))
        if dict(result.mappings().one()) != fields:
            raise SampleIdentityConflict("sample ID already identifies a different measurement")
        return StorageOutcome.REPLAYED
