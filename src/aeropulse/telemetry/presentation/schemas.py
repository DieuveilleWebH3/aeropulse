"""Operation-local HTTP schemas for telemetry sample ingestion."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TelemetrySampleRequest(BaseModel):
    """Validated request after strict local JSON decoding."""

    model_config = ConfigDict(extra="forbid", strict=True)

    sample_id: UUID = Field(
        description="Producer-generated UUID in hyphenated 8-4-4-4-12 hexadecimal form."
    )
    equipment_id: UUID = Field(
        description="Existing Equipment UUID in hyphenated 8-4-4-4-12 hexadecimal form."
    )
    metric: str = Field(
        description=(
            "Metric text; Telemetry trims and lowercases it, then requires 1-64 "
            "characters matching [a-z][a-z0-9_]*. ASCII controls and unpaired "
            "surrogates are invalid."
        )
    )
    value: float = Field(
        description="Finite JSON number convertible to binary64; booleans and strings are invalid."
    )
    unit: str = Field(
        description=(
            "Unit text; Telemetry trims it, preserves case and Unicode, and requires "
            "1-24 characters. ASCII controls and unpaired surrogates are invalid."
        )
    )
    observed_at: datetime = Field(
        description=(
            "Calendar timestamp with uppercase T and Z or ±HH:MM; optional fraction has "
            "1-6 ASCII digits and offsets range through ±23:59."
        )
    )


class TelemetryInsertedAcknowledgement(BaseModel):
    """Acknowledgement for a newly committed measurement."""

    model_config = ConfigDict(extra="forbid", strict=True)

    sample_id: UUID
    outcome: Literal["inserted"]


class TelemetryReplayAcknowledgement(BaseModel):
    """Acknowledgement for a committed idempotent replay."""

    model_config = ConfigDict(extra="forbid", strict=True)

    sample_id: UUID
    outcome: Literal["replayed"]


TelemetryErrorCode = Literal[
    "unsupported_media_type",
    "telemetry_sample_too_large",
    "invalid_telemetry_sample",
    "equipment_not_found",
    "equipment_reference_unavailable",
    "sample_identity_conflict",
    "telemetry_ingestion_failed",
]


class TelemetryErrorDetail(BaseModel):
    """Fixed safe error details for the telemetry ingestion operation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    code: TelemetryErrorCode
    message: str
    field: str | None


class TelemetryErrorResponse(BaseModel):
    """Fixed safe error envelope for the telemetry ingestion operation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    error: TelemetryErrorDetail
