"""HTTP route for strict, transaction-owned telemetry sample ingestion."""

import asyncio
import json
import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from aeropulse.api.runtime import RuntimeResources
from aeropulse.ingestion import build_ingestion_handler
from aeropulse.telemetry.application.ingest import (
    EquipmentNotFound,
    EquipmentReferenceUnavailable,
    IngestTelemetryCommand,
)
from aeropulse.telemetry.domain.errors import TelemetryDomainError
from aeropulse.telemetry.domain.repositories import SampleIdentityConflict, StorageOutcome
from aeropulse.telemetry.presentation.schemas import (
    TelemetryErrorCode,
    TelemetryErrorDetail,
    TelemetryErrorResponse,
    TelemetryInsertedAcknowledgement,
    TelemetryReplayAcknowledgement,
    TelemetrySampleRequest,
)

MAX_REQUEST_BYTES = 4096
_UUID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
_TIMESTAMP_PATTERN = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T"
    r"(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]"
    r"(?:\.[0-9]{1,6})?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])\Z"
)
_CONTENT_TYPE_PATTERN = re.compile(
    r"[ \t]*application/json[ \t]*(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*"
    r'(?:utf-8|"utf-8")[ \t]*)?\Z',
    re.IGNORECASE,
)
_IDENTITY_PATTERN = re.compile(r"[ \t]*identity[ \t]*\Z", re.IGNORECASE)
_REQUEST_KEYS = frozenset({"sample_id", "equipment_id", "metric", "value", "unit", "observed_at"})

router = APIRouter()


class _InvalidRepresentation(ValueError):
    """An invalid or ambiguous JSON wire representation."""


class _UnexpectedOperationFailure(RuntimeError):
    """A sanitized marker for transaction or resource lifecycle failures."""


def _error_response(
    *,
    status_code: int,
    code: TelemetryErrorCode,
    message: str,
    field: str | None,
) -> JSONResponse:
    payload = TelemetryErrorResponse(
        error=TelemetryErrorDetail(code=code, message=message, field=field)
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(mode="json"),
    )


def _unsupported_media_response() -> JSONResponse:
    return _error_response(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        code="unsupported_media_type",
        message="Expected application/json with UTF-8 encoding.",
        field=None,
    )


def _too_large_response() -> JSONResponse:
    return _error_response(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        code="telemetry_sample_too_large",
        message="Telemetry sample exceeds 4096 bytes.",
        field=None,
    )


def _invalid_sample_response() -> JSONResponse:
    return _error_response(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        code="invalid_telemetry_sample",
        message="Invalid telemetry sample.",
        field=None,
    )


def _ingestion_failed_response() -> JSONResponse:
    return _error_response(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        code="telemetry_ingestion_failed",
        message="Telemetry ingestion failed.",
        field=None,
    )


def _header_values(request: Request, name: bytes) -> list[bytes]:
    """Return every raw instance of one request header."""
    raw_headers = cast(Sequence[tuple[bytes, bytes]], request.scope["headers"])
    lowered_name = name.lower()
    return [value for key, value in raw_headers if key.lower() == lowered_name]


def _media_is_supported(request: Request) -> bool:
    content_types = _header_values(request, b"content-type")
    if len(content_types) != 1:
        return False
    try:
        content_type = content_types[0].decode("ascii")
    except UnicodeDecodeError:
        return False
    if _CONTENT_TYPE_PATTERN.fullmatch(content_type) is None:
        return False

    encodings = _header_values(request, b"content-encoding")
    if not encodings:
        return True
    if len(encodings) != 1:
        return False
    try:
        content_encoding = encodings[0].decode("ascii")
    except UnicodeDecodeError:
        return False
    return _IDENTITY_PATTERN.fullmatch(content_encoding) is not None


async def _read_bounded_body(request: Request) -> bytes | None:
    """Buffer no more than the accepted body size, stopping at the first excess chunk."""
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_REQUEST_BYTES:
            return None
        body.extend(chunk)
    return bytes(body)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidRepresentation
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise _InvalidRepresentation(value)


def _finite_json_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise _InvalidRepresentation
    return number


def _contains_unpaired_surrogate(value: object) -> bool:
    if isinstance(value, str):
        return any(0xD800 <= ord(character) <= 0xDFFF for character in value)
    if isinstance(value, dict):
        return any(
            _contains_unpaired_surrogate(key) or _contains_unpaired_surrogate(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_unpaired_surrogate(item) for item in value)
    return False


def _parse_uuid(value: object) -> UUID:
    if not isinstance(value, str) or _UUID_PATTERN.fullmatch(value) is None:
        raise _InvalidRepresentation
    return UUID(value)


def _parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str) or _TIMESTAMP_PATTERN.fullmatch(value) is None:
        raise _InvalidRepresentation
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        parsed.astimezone(UTC)
    except (OverflowError, ValueError) as exc:
        raise _InvalidRepresentation from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise _InvalidRepresentation
    return parsed


def _decode_request_body(body: bytes) -> TelemetrySampleRequest:
    if not body:
        raise _InvalidRepresentation
    try:
        text = body.decode("utf-8", errors="strict")
        if text.startswith("\ufeff"):
            raise _InvalidRepresentation
        decoded = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
            parse_float=_finite_json_float,
        )
        if not isinstance(decoded, dict) or _contains_unpaired_surrogate(decoded):
            raise _InvalidRepresentation
        if set(decoded) != _REQUEST_KEYS:
            raise _InvalidRepresentation

        sample_id = _parse_uuid(decoded["sample_id"])
        equipment_id = _parse_uuid(decoded["equipment_id"])
        metric = decoded["metric"]
        unit = decoded["unit"]
        observed_at = _parse_timestamp(decoded["observed_at"])
        raw_value = decoded["value"]
        if not isinstance(metric, str) or not isinstance(unit, str):
            raise _InvalidRepresentation
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            raise _InvalidRepresentation
        try:
            value = float(raw_value)
        except (OverflowError, ValueError) as exc:
            raise _InvalidRepresentation from exc
        if not math.isfinite(value):
            raise _InvalidRepresentation

        return TelemetrySampleRequest.model_validate(
            {
                "sample_id": sample_id,
                "equipment_id": equipment_id,
                "metric": metric,
                "value": value,
                "unit": unit,
                "observed_at": observed_at,
            },
            strict=True,
        )
    except UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValidationError:
        raise _InvalidRepresentation from None
    except TypeError, ValueError, OverflowError:
        raise _InvalidRepresentation from None


async def _run_ingestion(
    resources: RuntimeResources,
    command: IngestTelemetryCommand,
) -> StorageOutcome:
    """Own commit, rollback and close for one telemetry HTTP operation."""
    try:
        session = resources.create_database_session()
    except Exception:
        raise _UnexpectedOperationFailure from None

    outcome: StorageOutcome | None = None
    handler_failure: Exception | None = None
    operation_failed = False
    cancellation: asyncio.CancelledError | None = None

    try:
        transaction = session.begin()
        await transaction.start()
        await session.connection(execution_options={"isolation_level": "READ COMMITTED"})
        try:
            outcome = await build_ingestion_handler(session).handle(command)
        except asyncio.CancelledError as exc:
            cancellation = exc
        except Exception as exc:
            handler_failure = exc

        if handler_failure is None and cancellation is None:
            try:
                await transaction.commit()
            except asyncio.CancelledError as exc:
                cancellation = exc
            except Exception:
                operation_failed = True
    except asyncio.CancelledError as exc:
        cancellation = exc
    except Exception:
        operation_failed = True

    try:
        if session.in_transaction():
            await session.rollback()
    except asyncio.CancelledError as exc:
        if cancellation is None:
            cancellation = exc
    except Exception:
        operation_failed = True

    try:
        await session.close()
    except asyncio.CancelledError as exc:
        if cancellation is None:
            cancellation = exc
    except Exception:
        operation_failed = True

    if cancellation is not None:
        raise cancellation
    if operation_failed:
        raise _UnexpectedOperationFailure from None
    if handler_failure is not None:
        raise handler_failure
    if outcome is None:
        raise _UnexpectedOperationFailure from None
    return outcome


def _success_response(sample_id: UUID, outcome: StorageOutcome) -> JSONResponse:
    acknowledgement: TelemetryInsertedAcknowledgement | TelemetryReplayAcknowledgement
    if outcome is StorageOutcome.INSERTED:
        acknowledgement = TelemetryInsertedAcknowledgement(
            sample_id=sample_id,
            outcome="inserted",
        )
        response_status = status.HTTP_201_CREATED
    else:
        acknowledgement = TelemetryReplayAcknowledgement(
            sample_id=sample_id,
            outcome="replayed",
        )
        response_status = status.HTTP_200_OK
    return JSONResponse(
        status_code=response_status,
        content=acknowledgement.model_dump(mode="json"),
    )


def _request_body_openapi() -> dict[str, object]:
    return {
        "required": True,
        "description": (
            "Accepts application/json with absent or UTF-8 charset and absent or identity "
            "Content-Encoding. The body is limited to 4096 actual bytes before strict UTF-8 "
            "decoding. Exactly six non-null members are required; duplicate decoded JSON member "
            "names, extra keys, coercions and non-finite numbers are rejected. Timestamps require "
            "uppercase T/Z, at most six fractional digits and offsets through ±23:59; metric and "
            "unit text is normalized by Telemetry after wire validation."
        ),
        "content": {
            "application/json": {
                "schema": TelemetrySampleRequest.model_json_schema(),
            }
        },
    }


def _error_openapi(
    *,
    status_code: int,
    description: str,
    examples: dict[str, dict[str, object]],
) -> dict[str, object]:
    return {
        "model": TelemetryErrorResponse,
        "description": description,
        "content": {
            "application/json": {
                "examples": examples,
            }
        },
    }


def _error_example(
    code: TelemetryErrorCode,
    message: str,
    field: str | None,
) -> dict[str, object]:
    return {
        "value": {
            "error": {
                "code": code,
                "message": message,
                "field": field,
            }
        }
    }


_OPENAPI_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_200_OK: {
        "model": TelemetryReplayAcknowledgement,
        "description": "A matching sample ID and canonical measurement were already committed.",
        "content": {
            "application/json": {
                "example": {
                    "sample_id": "c1b292fe-13c4-48b5-b69d-f2d4d1fd0609",
                    "outcome": "replayed",
                }
            }
        },
    },
    status.HTTP_201_CREATED: {
        "model": TelemetryInsertedAcknowledgement,
        "description": "The sample was committed for the first time.",
        "content": {
            "application/json": {
                "example": {
                    "sample_id": "c1b292fe-13c4-48b5-b69d-f2d4d1fd0609",
                    "outcome": "inserted",
                }
            }
        },
    },
    status.HTTP_404_NOT_FOUND: _error_openapi(
        status_code=status.HTTP_404_NOT_FOUND,
        description="The Equipment reference did not exist at lookup time.",
        examples={
            "equipment_not_found": _error_example(
                "equipment_not_found",
                "Equipment not found.",
                "equipment_id",
            )
        },
    ),
    status.HTTP_409_CONFLICT: _error_openapi(
        status_code=status.HTTP_409_CONFLICT,
        description="The reference disappeared during storage, or the sample ID conflicts.",
        examples={
            "equipment_reference_unavailable": _error_example(
                "equipment_reference_unavailable",
                "Equipment reference changed during ingestion.",
                "equipment_id",
            ),
            "sample_identity_conflict": _error_example(
                "sample_identity_conflict",
                "Sample ID already used for a different measurement.",
                "sample_id",
            ),
        },
    ),
    status.HTTP_413_CONTENT_TOO_LARGE: _error_openapi(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        description="The request body exceeded 4096 bytes.",
        examples={
            "telemetry_sample_too_large": _error_example(
                "telemetry_sample_too_large",
                "Telemetry sample exceeds 4096 bytes.",
                None,
            )
        },
    ),
    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE: _error_openapi(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        description="The media type or content encoding is unsupported.",
        examples={
            "unsupported_media_type": _error_example(
                "unsupported_media_type",
                "Expected application/json with UTF-8 encoding.",
                None,
            )
        },
    ),
    status.HTTP_422_UNPROCESSABLE_CONTENT: _error_openapi(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        description="The JSON representation or telemetry sample is invalid.",
        examples={
            "invalid_telemetry_sample": _error_example(
                "invalid_telemetry_sample",
                "Invalid telemetry sample.",
                None,
            )
        },
    ),
    status.HTTP_500_INTERNAL_SERVER_ERROR: _error_openapi(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        description="Unexpected processing, transaction, lookup or storage failure.",
        examples={
            "telemetry_ingestion_failed": _error_example(
                "telemetry_ingestion_failed",
                "Telemetry ingestion failed.",
                None,
            )
        },
    ),
}


@router.post(
    "/api/v1/telemetry/samples",
    operation_id="ingest_telemetry_sample",
    tags=["telemetry"],
    status_code=status.HTTP_201_CREATED,
    response_model=None,
    responses=_OPENAPI_RESPONSES,
    openapi_extra={"requestBody": _request_body_openapi()},
)
async def ingest_telemetry_sample(request: Request) -> Response:
    """Validate and synchronously commit one producer-identified telemetry sample."""
    try:
        return await _ingest(request)
    except Exception:
        # Keep unexpected failures, including post-commit serialization, local.
        # Cancellation propagates. The producer can retry with the original ID.
        return _ingestion_failed_response()


async def _ingest(request: Request) -> Response:
    if not _media_is_supported(request):
        return _unsupported_media_response()

    body = await _read_bounded_body(request)
    if body is None:
        return _too_large_response()

    try:
        payload = _decode_request_body(body)
    except _InvalidRepresentation:
        return _invalid_sample_response()

    command = IngestTelemetryCommand(
        sample_id=payload.sample_id,
        equipment_id=payload.equipment_id,
        metric=payload.metric,
        value=payload.value,
        unit=payload.unit,
        observed_at=payload.observed_at,
    )
    resources = cast(
        RuntimeResources | None,
        getattr(request.app.state, "runtime_resources", None),
    )
    if resources is None:
        return _ingestion_failed_response()

    try:
        outcome = await _run_ingestion(resources, command)
    except EquipmentNotFound:
        return _error_response(
            status_code=status.HTTP_404_NOT_FOUND,
            code="equipment_not_found",
            message="Equipment not found.",
            field="equipment_id",
        )
    except EquipmentReferenceUnavailable:
        return _error_response(
            status_code=status.HTTP_409_CONFLICT,
            code="equipment_reference_unavailable",
            message="Equipment reference changed during ingestion.",
            field="equipment_id",
        )
    except SampleIdentityConflict:
        return _error_response(
            status_code=status.HTTP_409_CONFLICT,
            code="sample_identity_conflict",
            message="Sample ID already used for a different measurement.",
            field="sample_id",
        )
    except TelemetryDomainError:
        return _invalid_sample_response()

    return _success_response(payload.sample_id, outcome)
