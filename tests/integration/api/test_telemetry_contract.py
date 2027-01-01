"""Public HTTP contract tests for strict telemetry sample ingestion."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from aeropulse.api.app import create_app
from aeropulse.fleet.presentation.dependencies import get_register_aircraft_handler
from aeropulse.settings import Environment, Settings
from aeropulse.telemetry.application.ingest import (
    EquipmentNotFound,
    EquipmentReferenceUnavailable,
    IngestTelemetryCommand,
)
from aeropulse.telemetry.domain.errors import InvalidTelemetryMetric
from aeropulse.telemetry.domain.repositories import SampleIdentityConflict, StorageOutcome
from aeropulse.telemetry.domain.sample import TelemetrySample
from aeropulse.telemetry.presentation import routes as telemetry_routes
from aeropulse.telemetry.presentation.schemas import (
    TelemetryErrorResponse,
    TelemetryInsertedAcknowledgement,
    TelemetryReplayAcknowledgement,
)

SAMPLE_ID = UUID("c1b292fe-13c4-48b5-b69d-f2d4d1fd0609")
EQUIPMENT_ID = UUID("17372160-d3be-4851-a15a-99e28be28e3a")
SAMPLE_PATH = "/api/v1/telemetry/samples"
TIMESTAMP = "2027-01-01T10:00:00.123456Z"


@dataclass
class RecordingSession:
    trace: list[str]
    fail_commit: bool = False
    fail_rollback: bool = False
    fail_close: bool = False
    active: bool = False

    def begin(self) -> RecordingTransaction:
        self.trace.append("transaction.begin")
        return RecordingTransaction(self)

    def in_transaction(self) -> bool:
        return self.active

    async def connection(self, *, execution_options: dict[str, str]) -> object:
        assert execution_options == {"isolation_level": "READ COMMITTED"}
        self.trace.append("transaction.read_committed")
        return object()

    async def rollback(self) -> None:
        self.trace.append("rollback")
        if self.fail_rollback:
            raise RuntimeError("rollback sentinel")
        self.active = False

    async def close(self) -> None:
        self.trace.append("close")
        if self.fail_close:
            raise RuntimeError("close sentinel")


class RecordingTransaction:
    def __init__(self, session: RecordingSession) -> None:
        self.session = session

    async def start(self) -> None:
        self.session.active = True
        self.session.trace.append("transaction.start")

    async def commit(self) -> None:
        self.session.trace.append("commit")
        if self.session.fail_commit:
            raise RuntimeError("commit sentinel")
        self.session.active = False


class RecordingResources:
    def __init__(self, trace: list[str]) -> None:
        self.trace = trace
        self.session = RecordingSession(trace)
        self.session_creations = 0

    def create_database_session(self) -> AsyncSession:
        self.session_creations += 1
        self.trace.append("session.create")
        return cast(AsyncSession, self.session)

    async def is_ready(self) -> bool:
        return True

    async def close(self) -> None:
        return None


class RecordingHandler:
    def __init__(
        self,
        trace: list[str],
        outcome: StorageOutcome = StorageOutcome.INSERTED,
        error: Exception | None = None,
    ) -> None:
        self.trace = trace
        self.outcome = outcome
        self.error = error
        self.commands: list[IngestTelemetryCommand] = []

    async def handle(self, command: IngestTelemetryCommand) -> StorageOutcome:
        self.commands.append(command)
        if self.error is not None:
            raise self.error
        TelemetrySample(
            id=command.sample_id,
            equipment_id=command.equipment_id,
            metric=command.metric,
            value=command.value,
            unit=command.unit,
            observed_at=command.observed_at,
        )
        self.trace.append("handler.return")
        return self.outcome


class ResponseStartRecorder:
    def __init__(self, app: ASGIApp, trace: list[str]) -> None:
        self.app = app
        self.trace = trace

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def record_send(message: Message) -> None:
            if scope["type"] == "http" and message["type"] == "http.response.start":
                self.trace.append("response.start")
            await send(message)

        await self.app(scope, receive, record_send)


@pytest.fixture
def settings() -> Settings:
    return Settings.model_validate(
        {
            "app_name": "AeroPulse Telemetry Test",
            "environment": Environment.TEST,
            "debug": False,
            "database_url": "postgresql+asyncpg://unused@127.0.0.1:5432/aeropulse",
            "redis_url": "redis://127.0.0.1:6379/0",
        }
    )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def valid_payload() -> dict[str, object]:
    return {
        "sample_id": str(SAMPLE_ID),
        "equipment_id": str(EQUIPMENT_ID),
        "metric": " Oil_Temperature ",
        "value": 82.5,
        "unit": " °C ",
        "observed_at": TIMESTAMP,
    }


def encode_payload(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def make_app(
    settings: Settings,
    resources: RecordingResources,
    *,
    debug: bool = False,
) -> FastAPI:
    configured = settings.model_copy(update={"debug": debug})
    app = create_app(configured, runtime_resources_factory=lambda _: resources)
    app.state.runtime_resources = resources
    return app


def install_handler(
    monkeypatch: pytest.MonkeyPatch,
    handler: RecordingHandler,
) -> None:
    monkeypatch.setattr(
        telemetry_routes,
        "build_ingestion_handler",
        lambda session: handler,
    )


def post(
    client: TestClient,
    body: bytes,
    headers: list[tuple[str, str]] | dict[str, str] | None = None,
) -> Any:
    return client.post(
        SAMPLE_PATH,
        content=body,
        headers=headers if headers is not None else {"Content-Type": "application/json"},
    )


def assert_error(
    response: Any,
    status_code: int,
    code: str,
    message: str,
    field: str | None,
) -> None:
    assert response.status_code == status_code
    TelemetryErrorResponse.model_validate_json(response.content)
    assert response.json() == {
        "error": {
            "code": code,
            "message": message,
            "field": field,
        }
    }


@pytest.mark.parametrize(
    ("outcome", "status_code", "acknowledgement"),
    [
        (
            StorageOutcome.INSERTED,
            201,
            {"sample_id": str(SAMPLE_ID), "outcome": "inserted"},
        ),
        (
            StorageOutcome.REPLAYED,
            200,
            {"sample_id": str(SAMPLE_ID), "outcome": "replayed"},
        ),
    ],
)
def test_success_acknowledgement_follows_handler_commit_and_close(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    outcome: StorageOutcome,
    status_code: int,
    acknowledgement: dict[str, str],
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace, outcome=outcome)
    install_handler(monkeypatch, handler)
    app = make_app(settings, resources)
    create_acknowledgement = telemetry_routes._success_response

    def record_acknowledgement(
        sample_id: UUID,
        result: StorageOutcome,
    ) -> Any:
        trace.append("acknowledgement.create")
        return create_acknowledgement(sample_id, result)

    monkeypatch.setattr(telemetry_routes, "_success_response", record_acknowledgement)

    with TestClient(ResponseStartRecorder(app, trace), raise_server_exceptions=False) as client:
        response = post(client, encode_payload(valid_payload()))

    assert response.status_code == status_code
    assert response.json() == acknowledgement
    assert set(response.json()) == {"sample_id", "outcome"}
    if outcome is StorageOutcome.INSERTED:
        TelemetryInsertedAcknowledgement.model_validate_json(response.content)
    else:
        TelemetryReplayAcknowledgement.model_validate_json(response.content)
    assert handler.commands == [
        IngestTelemetryCommand(
            sample_id=SAMPLE_ID,
            equipment_id=EQUIPMENT_ID,
            metric=" Oil_Temperature ",
            value=82.5,
            unit=" °C ",
            observed_at=datetime(2027, 1, 1, 10, 0, 0, 123456, tzinfo=UTC),
        )
    ]
    assert trace.index("handler.return") < trace.index("commit")
    assert trace.index("transaction.read_committed") < trace.index("handler.return")
    assert trace.index("commit") < trace.index("close")
    assert trace.index("close") < trace.index("acknowledgement.create")
    assert trace.index("acknowledgement.create") < trace.index("response.start")


def test_hyphenated_uppercase_uuids_are_accepted_and_acknowledged_lowercase(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    payload = {
        **valid_payload(),
        "sample_id": str(SAMPLE_ID).upper(),
        "equipment_id": str(EQUIPMENT_ID).upper(),
    }
    with TestClient(make_app(settings, resources), raise_server_exceptions=False) as client:
        response = post(client, encode_payload(payload))

    assert response.status_code == 201
    assert response.json() == {"sample_id": str(SAMPLE_ID), "outcome": "inserted"}
    assert handler.commands[0].sample_id == SAMPLE_ID
    assert handler.commands[0].equipment_id == EQUIPMENT_ID


@pytest.mark.parametrize(
    ("header_list", "body"),
    [
        ([], encode_payload(valid_payload())),
        ([("Content-Type", "text/plain")], b"{"),
        ([("Content-Type", "application/problem+json")], b"{"),
        ([("Content-Type", "application/json; charset=latin-1")], b"{"),
        ([("Content-Type", "application/json; charset=utf-8; charset=utf-8")], b"{"),
        ([("Content-Type", "application/json; charset=utf-8; version=1")], b"{"),
        ([("Content-Type", "application/json"), ("Content-Type", "application/json")], b"{"),
        (
            [("Content-Type", "application/json"), ("Content-Encoding", "gzip")],
            b"{",
        ),
        (
            [
                ("Content-Type", "application/json"),
                ("Content-Encoding", "identity"),
                ("Content-Encoding", "identity"),
            ],
            b"{",
        ),
    ],
)
def test_unsupported_headers_precede_malformed_body_and_do_no_io(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    header_list: list[tuple[str, str]],
    body: bytes,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    with TestClient(
        make_app(settings, resources),
        raise_server_exceptions=False,
    ) as client:
        response = post(client, body, header_list)

    assert_error(
        response,
        415,
        "unsupported_media_type",
        "Expected application/json with UTF-8 encoding.",
        None,
    )
    assert resources.session_creations == 0
    assert handler.commands == []


@pytest.mark.parametrize(
    ("body", "description"),
    [
        (b"", "empty"),
        (b'{"metric":' + b"[" * 1900 + b"0" + b"]" * 1900 + b"}", "excessive nesting"),
        (b"{", "malformed"),
        (b"\xff", "invalid UTF-8"),
        (b'{"metric":"\xb0"}', "Latin-1 content"),
        (b"\xef\xbb\xbf{}", "BOM"),
        (b"{} trailing", "trailing content"),
        (
            b'{"sample_id":"x","sample_id":"y"}',
            "duplicate literal key",
        ),
        (
            b'{"sample_id":"x","\\u0073ample_id":"y"}',
            "duplicate decoded key",
        ),
        (encode_payload({**valid_payload(), "sample_id": None}), "null identifier"),
        *(
            (encode_payload({**valid_payload(), key: None}), f"null {key}")
            for key in valid_payload()
        ),
        (
            encode_payload({key: value for key, value in valid_payload().items() if key != "unit"}),
            "missing member",
        ),
        (encode_payload({**valid_payload(), "unexpected": 1}), "extra member"),
        (encode_payload(list(valid_payload().values())), "array"),
        (encode_payload(42), "scalar"),
        (
            encode_payload({**valid_payload(), "\ud800": "invalid key"}),
            "unpaired surrogate key",
        ),
        (
            encode_payload({**valid_payload(), "sample_id": "c1b292fe-13c4-48b5-b69df2d4d1fd0609"}),
            "UUID form",
        ),
        (encode_payload({**valid_payload(), "value": True}), "boolean number"),
        (encode_payload({**valid_payload(), "value": "82.5"}), "string number"),
        (b'{"sample_id":NaN}', "NaN"),
        (b'{"sample_id":Infinity}', "Infinity"),
        (b'{"sample_id":-Infinity}', "negative infinity"),
        (b'{"sample_id":1e400}', "binary64 overflow"),
        (encode_payload({**valid_payload(), "observed_at": "2027-02-29T10:00:00Z"}), "date"),
        (encode_payload({**valid_payload(), "observed_at": "2027-01-01T10:00:00"}), "naive"),
        (encode_payload({**valid_payload(), "observed_at": "2027-01-01"}), "date-only"),
        (encode_payload({**valid_payload(), "observed_at": "1735725600"}), "epoch"),
        (
            encode_payload({**valid_payload(), "observed_at": "2027-01-01T10:00:00.1234567Z"}),
            "excess timestamp precision",
        ),
        (
            encode_payload({**valid_payload(), "observed_at": "2027-01-01T10:00:60Z"}),
            "leap second",
        ),
        (
            encode_payload({**valid_payload(), "observed_at": "2027-01-01T10:00:00+24:00"}),
            "offset hour",
        ),
        (
            encode_payload({**valid_payload(), "observed_at": "2027-01-01T10:00:00+01:60"}),
            "offset minute",
        ),
        (
            encode_payload({**valid_payload(), "observed_at": "0001-01-01T00:00:00+23:59"}),
            "UTC underflow",
        ),
        (
            encode_payload({**valid_payload(), "observed_at": "9999-12-31T23:59:59-23:59"}),
            "UTC overflow",
        ),
    ],
)
def test_invalid_representation_returns_one_safe_422_without_session_creation(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    description: str,
) -> None:
    del description
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    with TestClient(
        make_app(settings, resources),
        raise_server_exceptions=False,
    ) as client:
        response = post(client, body)

    assert_error(response, 422, "invalid_telemetry_sample", "Invalid telemetry sample.", None)
    assert resources.session_creations == 0
    assert handler.commands == []


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("sample_id", "\ud800"),
        ("equipment_id", "\ud800"),
        ("metric", "\ud800"),
        ("unit", "\ud800"),
        ("observed_at", "\ud800"),
    ],
)
def test_unpaired_surrogates_in_any_string_member_are_rejected(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    invalid_value: str,
) -> None:
    payload = valid_payload()
    payload[field] = invalid_value
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    with TestClient(
        make_app(settings, resources),
        raise_server_exceptions=False,
    ) as client:
        response = post(client, encode_payload(payload))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_telemetry_sample"
    assert resources.session_creations == 0


def test_domain_invalid_sample_is_rejected_before_lookup_or_storage(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    lookup_calls: list[UUID] = []
    storage_calls: list[object] = []

    class Lookup:
        async def exists(self, equipment_id: UUID) -> bool:
            lookup_calls.append(equipment_id)
            return True

    class Storage:
        async def store(self, sample: Any) -> StorageOutcome:
            storage_calls.append(sample)
            return StorageOutcome.INSERTED

    from aeropulse.telemetry.application.ingest import IngestTelemetryHandler

    monkeypatch.setattr(
        telemetry_routes,
        "build_ingestion_handler",
        lambda session: IngestTelemetryHandler(Lookup(), Storage()),
    )
    for invalid_field, invalid_value in (
        ("metric", "   "),
        ("metric", "x" * 65),
        ("metric", "rpm\n"),
        ("unit", "x" * 25),
        ("unit", "°C\x7f"),
    ):
        payload = {**valid_payload(), invalid_field: invalid_value}
        with TestClient(
            make_app(settings, resources),
            raise_server_exceptions=False,
        ) as client:
            response = post(client, encode_payload(payload))

        assert_error(response, 422, "invalid_telemetry_sample", "Invalid telemetry sample.", None)
    assert lookup_calls == []
    assert storage_calls == []
    assert resources.session_creations == 5
    assert trace.count("rollback") == 5
    assert trace.count("close") == 5


def test_valid_media_parameters_and_identity_encoding_are_accepted(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    headers = [
        ("Content-Type", ' APPLICATION/JSON ; CHARSET = "UTF-8" \t'),
        ("Content-Encoding", " IDENTITY "),
    ]
    with TestClient(
        make_app(settings, resources),
        raise_server_exceptions=False,
    ) as client:
        response = post(client, encode_payload(valid_payload()), headers)

    assert response.status_code == 201
    assert response.json()["outcome"] == "inserted"
    assert len(handler.commands) == 1


@pytest.mark.anyio
async def test_raw_streaming_body_limit_counts_actual_bytes_without_content_length(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    app = make_app(settings, resources)
    app.state.streaming_headers = []

    class HeaderRecorder:
        def __init__(self, downstream: ASGIApp) -> None:
            self.downstream = downstream

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http" and scope["path"] == SAMPLE_PATH:
                app.state.streaming_headers.append(list(scope["headers"]))
            await self.downstream(scope, receive, send)

    async def over_limit_chunks() -> AsyncIterator[bytes]:
        base = json.dumps(valid_payload(), ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        padded = base + b" " * (4097 - len(base))
        yield padded[:4095]
        yield padded[4095:4097]

    async with AsyncClient(
        transport=ASGITransport(
            app=HeaderRecorder(app),
            raise_app_exceptions=False,
        ),
        base_url="http://test",
    ) as client:
        response = await client.post(
            SAMPLE_PATH,
            content=over_limit_chunks(),
            headers={"Content-Type": "application/json"},
        )

    assert_error(
        response,
        413,
        "telemetry_sample_too_large",
        "Telemetry sample exceeds 4096 bytes.",
        None,
    )
    assert b"content-length" not in {key.lower() for key, _ in app.state.streaming_headers[0]}
    assert resources.session_creations == 0
    assert handler.commands == []


@pytest.mark.anyio
async def test_exact_4096_streamed_bytes_are_accepted_and_oversize_skips_parser(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del settings
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    app = make_app(
        Settings.model_validate(
            {
                "app_name": "stream",
                "environment": Environment.TEST,
                "debug": False,
                "database_url": "postgresql+asyncpg://unused@127.0.0.1:5432/aeropulse",
                "redis_url": "redis://127.0.0.1:6379/0",
            }
        ),
        resources,
    )
    decode = telemetry_routes._decode_request_body
    parser_calls = 0

    def record_decode(body: bytes) -> Any:
        nonlocal parser_calls
        parser_calls += 1
        return decode(body)

    monkeypatch.setattr(telemetry_routes, "_decode_request_body", record_decode)

    async def utf8_chunks(size: int) -> AsyncIterator[bytes]:
        raw = json.dumps(valid_payload(), ensure_ascii=False).encode("utf-8").ljust(size)
        assert len(raw) == size
        assert len(raw.decode("utf-8")) == size - 1
        split = raw.index("°".encode()) + 1
        yield raw[:split]
        yield raw[split:4096]
        if size > 4096:
            yield raw[4096:]
            raise AssertionError("consumer read past excess byte")

    async def excessive_malformed_chunks() -> AsyncIterator[bytes]:
        yield b"{" + b" " * 4095
        yield b"x"
        raise AssertionError("stream consumer read beyond the first excess byte")

    async def excessive_single_chunk() -> AsyncIterator[bytes]:
        yield b"{" + b" " * 4096

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        exact = await client.post(
            SAMPLE_PATH,
            content=utf8_chunks(4096),
            headers={"Content-Type": "application/json"},
        )
        assert exact.status_code == 201
        assert parser_calls == 1

        resources.session = RecordingSession(trace)
        before_oversized = parser_calls
        multibyte = await client.post(
            SAMPLE_PATH,
            content=utf8_chunks(4097),
            headers={"Content-Type": "application/json"},
        )
        assert_error(
            multibyte,
            413,
            "telemetry_sample_too_large",
            "Telemetry sample exceeds 4096 bytes.",
            None,
        )
        excessive = await client.post(
            SAMPLE_PATH,
            content=excessive_malformed_chunks(),
            headers={"Content-Type": "application/json"},
        )
        single_chunk = await client.post(
            SAMPLE_PATH,
            content=excessive_single_chunk(),
            headers={"Content-Type": "application/json"},
        )
        misleading_length = await client.post(
            SAMPLE_PATH,
            content=b"{" + b" " * 4096,
            headers={
                "Content-Type": "application/json",
                "Content-Length": "1",
            },
        )

    assert_error(
        excessive,
        413,
        "telemetry_sample_too_large",
        "Telemetry sample exceeds 4096 bytes.",
        None,
    )
    assert_error(
        single_chunk,
        413,
        "telemetry_sample_too_large",
        "Telemetry sample exceeds 4096 bytes.",
        None,
    )
    assert_error(
        misleading_length,
        413,
        "telemetry_sample_too_large",
        "Telemetry sample exceeds 4096 bytes.",
        None,
    )
    assert parser_calls == before_oversized


def assert_safe_logs(caplog: pytest.LogCaptureFixture) -> None:
    assert all(
        marker not in caplog.text
        for marker in ("sentinel", "traceback", "secret", "private_reading_marker")
    )
    standard = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}
    for record in caplog.records:
        if record.name.split(".")[0] != "aeropulse":
            continue
        assert not record.exc_info and not record.exc_text and not record.stack_info
        assert set(vars(record)) - standard <= {"operation", "category"}
        for marker in (
            "sentinel",
            "secret",
            "private_reading_marker",
            str(SAMPLE_ID),
            str(EQUIPMENT_ID),
        ):
            assert marker not in repr(vars(record))


@pytest.mark.parametrize("debug", [False, True])
@pytest.mark.parametrize(
    ("error", "status_code", "code", "message", "field"),
    [
        (
            EquipmentNotFound("secret equipment"),
            404,
            "equipment_not_found",
            "Equipment not found.",
            "equipment_id",
        ),
        (
            EquipmentReferenceUnavailable("driver secret"),
            409,
            "equipment_reference_unavailable",
            "Equipment reference changed during ingestion.",
            "equipment_id",
        ),
        (
            SampleIdentityConflict("historical secret"),
            409,
            "sample_identity_conflict",
            "Sample ID already used for a different measurement.",
            "sample_id",
        ),
        (
            InvalidTelemetryMetric("raw metric sentinel"),
            422,
            "invalid_telemetry_sample",
            "Invalid telemetry sample.",
            None,
        ),
    ],
)
def test_named_handler_failures_are_sanitized_and_rolled_back(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    debug: bool,
    error: Exception,
    status_code: int,
    code: str,
    message: str,
    field: str | None,
) -> None:
    caplog.set_level(logging.DEBUG, logger="aeropulse")
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace, error=error)
    install_handler(monkeypatch, handler)
    with TestClient(
        make_app(settings, resources, debug=debug),
        raise_server_exceptions=False,
    ) as client:
        response = post(client, encode_payload(valid_payload()))

    assert_error(response, status_code, code, message, field)
    assert "rollback" in trace
    assert trace[-1] == "close"
    assert "commit" not in trace
    assert_safe_logs(caplog)
    assert "secret" not in response.text
    assert "sentinel" not in response.text


@pytest.mark.parametrize("debug", [False, True])
def test_unexpected_failures_are_fixed_under_debug_and_do_not_disclose(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    debug: bool,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    caplog.set_level(logging.DEBUG, logger="aeropulse")
    handler = RecordingHandler(trace, error=RuntimeError("SQL sentinel traceback secret"))
    install_handler(monkeypatch, handler)
    with TestClient(
        make_app(settings, resources, debug=debug),
        raise_server_exceptions=False,
    ) as client:
        payload = {**valid_payload(), "metric": "private_reading_marker"}
        response = post(client, encode_payload(payload))

    assert_error(response, 500, "telemetry_ingestion_failed", "Telemetry ingestion failed.", None)
    assert all(
        marker not in response.text
        for marker in ("sentinel", "traceback", "secret", "private_reading_marker")
    )
    assert_safe_logs(caplog)
    assert trace[-1] == "close"


@pytest.mark.parametrize(
    ("failure", "response_status", "expected_cleanup"),
    [
        ("commit", 500, ["rollback", "close"]),
        ("close", 500, ["commit", "close"]),
        ("rollback", 500, ["rollback", "close"]),
    ],
)
def test_transaction_and_session_teardown_failures_never_acknowledge_success(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
    response_status: int,
    expected_cleanup: list[str],
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    if failure == "commit":
        resources.session.fail_commit = True
    elif failure == "close":
        resources.session.fail_close = True
    else:
        resources.session.fail_rollback = True
    handler = RecordingHandler(
        trace,
        error=EquipmentNotFound("hidden") if failure == "rollback" else None,
    )
    install_handler(monkeypatch, handler)
    original = telemetry_routes._success_response

    def record_ack(sample_id: UUID, outcome: StorageOutcome) -> Any:
        trace.append("acknowledgement.create")
        return original(sample_id, outcome)

    monkeypatch.setattr(telemetry_routes, "_success_response", record_ack)
    app = make_app(settings, resources)
    with TestClient(ResponseStartRecorder(app, trace), raise_server_exceptions=False) as client:
        response = post(client, encode_payload(valid_payload()))

    assert response.status_code == response_status
    assert response.json()["error"]["code"] == "telemetry_ingestion_failed"
    assert trace[-3:] == [*expected_cleanup, "response.start"]
    assert "acknowledgement.create" not in trace


def test_openapi_models_examples_and_route_local_validation_contract(
    settings: Settings,
) -> None:
    resources = RecordingResources([])
    app = make_app(settings, resources)
    schema = app.openapi()
    operation = schema["paths"][SAMPLE_PATH]["post"]

    assert operation["operationId"] == "ingest_telemetry_sample"
    assert "telemetry" in operation["tags"]
    assert operation["requestBody"]["required"] is True
    request_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert request_schema["required"] == [
        "sample_id",
        "equipment_id",
        "metric",
        "value",
        "unit",
        "observed_at",
    ]
    assert "4096" in operation["requestBody"]["description"]
    assert set(operation["responses"]) == {"200", "201", "404", "409", "413", "415", "422", "500"}
    assert operation["responses"]["201"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/TelemetryInsertedAcknowledgement"
    )
    assert operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/TelemetryReplayAcknowledgement"
    )
    assert operation["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "/TelemetryErrorResponse"
    )
    assert "HTTPValidationError" not in str(operation["responses"]["422"])

    error_schema = schema["components"]["schemas"]["TelemetryErrorDetail"]
    assert error_schema["required"] == ["code", "message", "field"]
    assert {"type": "null"} in error_schema["properties"]["field"]["anyOf"]
    TelemetryInsertedAcknowledgement.model_validate_json(
        json.dumps(operation["responses"]["201"]["content"]["application/json"]["example"])
    )
    TelemetryReplayAcknowledgement.model_validate_json(
        json.dumps(operation["responses"]["200"]["content"]["application/json"]["example"])
    )

    for code, outcome in (("200", "replayed"), ("201", "inserted")):
        content = operation["responses"][code]["content"]["application/json"]
        assert content["example"] == {"sample_id": str(SAMPLE_ID), "outcome": outcome}

    expected_errors: dict[str, dict[str, tuple[str, str | None]]] = {
        "404": {"equipment_not_found": ("Equipment not found.", "equipment_id")},
        "409": {
            "equipment_reference_unavailable": (
                "Equipment reference changed during ingestion.",
                "equipment_id",
            ),
            "sample_identity_conflict": (
                "Sample ID already used for a different measurement.",
                "sample_id",
            ),
        },
        "413": {"telemetry_sample_too_large": ("Telemetry sample exceeds 4096 bytes.", None)},
        "415": {"unsupported_media_type": ("Expected application/json with UTF-8 encoding.", None)},
        "422": {"invalid_telemetry_sample": ("Invalid telemetry sample.", None)},
        "500": {"telemetry_ingestion_failed": ("Telemetry ingestion failed.", None)},
    }
    for status_code, expected in expected_errors.items():
        content = operation["responses"][status_code]["content"]["application/json"]
        assert content["schema"]["$ref"] == "#/components/schemas/TelemetryErrorResponse"
        examples = content["examples"]
        assert set(examples) == set(expected)
        for code, (message, field) in expected.items():
            value = examples[code]["value"]
            TelemetryErrorResponse.model_validate(value)
            assert value == {"error": {"code": code, "message": message, "field": field}}


def test_duplicate_header_and_oversized_malformed_body_keep_media_precedence(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    monkeypatch.setattr(
        telemetry_routes,
        "_decode_request_body",
        lambda body: (_ for _ in ()).throw(AssertionError("parser must not run")),
    )
    with TestClient(
        make_app(settings, resources),
        raise_server_exceptions=False,
    ) as client:
        response = post(
            client,
            b"{" + b"x" * 4097,
            [
                ("Content-Type", "application/json"),
                ("Content-Type", "text/plain"),
            ],
        )

    assert response.status_code == 415
    assert resources.session_creations == 0


@pytest.mark.anyio
async def test_timestamp_offset_boundaries_and_surrogate_pair_reach_handler(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del settings
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace)
    install_handler(monkeypatch, handler)
    app = make_app(
        Settings.model_validate(
            {
                "app_name": "valid cases",
                "environment": Environment.TEST,
                "debug": False,
                "database_url": "postgresql+asyncpg://unused@127.0.0.1:5432/aeropulse",
                "redis_url": "redis://127.0.0.1:6379/0",
            }
        ),
        resources,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        valid_cases = [
            (offset, " Oil_Temperature ", 82.5, "😀")
            for offset in ("+23:59", "-23:59", "+00:00", "-00:00", "+14:00", "-14:00")
        ]
        valid_cases.extend(
            [
                ("+00:00", " A ", 0.0, " X "),
                ("+00:00", f" {'A' * 64} ", -0.5, f" {'U' * 24} "),
            ]
        )
        for offset, metric, value, unit in valid_cases:
            payload = {
                **valid_payload(),
                "observed_at": f"2027-01-01T12:00:00.123456{offset}",
                "metric": metric,
                "value": value,
                "unit": unit,
            }
            response = await client.post(
                SAMPLE_PATH,
                content=encode_payload(payload),
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code == 201

        assert len(handler.commands) == len(valid_cases)
        assert handler.commands[-1].metric == f" {'A' * 64} "
        assert handler.commands[-1].unit == f" {'U' * 24} "
        assert handler.commands[-1].value == -0.5


def test_fixed_error_contract_is_independent_of_validator_details(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    handler = RecordingHandler(trace, error=InvalidTelemetryMetric("value=secret"))
    install_handler(monkeypatch, handler)
    with TestClient(
        make_app(settings, resources),
        raise_server_exceptions=False,
    ) as client:
        response = post(client, encode_payload(valid_payload()))

    assert_error(response, 422, "invalid_telemetry_sample", "Invalid telemetry sample.", None)
    assert "secret" not in response.text


@pytest.mark.anyio
async def test_cancelled_handler_rolls_back_and_closes_then_propagates(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del settings
    trace: list[str] = []
    resources = RecordingResources(trace)

    class CancelledHandler:
        async def handle(self, command: IngestTelemetryCommand) -> StorageOutcome:
            raise asyncio.CancelledError

    monkeypatch.setattr(
        telemetry_routes,
        "build_ingestion_handler",
        lambda session: CancelledHandler(),
    )
    app = make_app(
        Settings.model_validate(
            {
                "app_name": "cancel",
                "environment": Environment.TEST,
                "debug": False,
                "database_url": "postgresql+asyncpg://unused@127.0.0.1:5432/aeropulse",
                "redis_url": "redis://127.0.0.1:6379/0",
            }
        ),
        resources,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=True),
        base_url="http://test",
    ) as client:
        with pytest.raises(asyncio.CancelledError):
            await client.post(
                SAMPLE_PATH,
                content=encode_payload(valid_payload()),
                headers={"Content-Type": "application/json"},
            )
    assert "rollback" in trace
    assert "close" in trace


@pytest.mark.parametrize("debug", [False, True])
def test_acknowledgement_failure_after_commit_is_sanitized(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    debug: bool,
) -> None:
    trace: list[str] = []
    resources = RecordingResources(trace)
    install_handler(monkeypatch, RecordingHandler(trace))

    def fail_ack(sample_id: UUID, outcome: StorageOutcome) -> None:
        trace.append("ack.failed")
        raise RuntimeError("serialization sentinel")

    monkeypatch.setattr(telemetry_routes, "_success_response", fail_ack)
    app = make_app(settings, resources, debug=debug)
    with TestClient(ResponseStartRecorder(app, trace), raise_server_exceptions=False) as client:
        response = post(client, encode_payload(valid_payload()))

    assert trace[-4:] == ["commit", "close", "ack.failed", "response.start"]
    assert_error(response, 500, "telemetry_ingestion_failed", "Telemetry ingestion failed.", None)
    assert "serialization sentinel" not in response.text + caplog.text


def test_fleet_validation_and_telemetry_keep_distinct_422_envelopes(settings: Settings) -> None:
    resources = RecordingResources([])
    app = make_app(settings, resources)
    app.dependency_overrides[get_register_aircraft_handler] = lambda: object()
    with TestClient(app) as client:
        telemetry = post(client, b"{}")
        fleet = client.post("/api/v1/aircraft", json={})
    assert_error(telemetry, 422, "invalid_telemetry_sample", "Invalid telemetry sample.", None)
    assert fleet.status_code == 422
    assert set(fleet.json()) == {"detail"}
    assert any(
        item["loc"] == ["body", "registration"] and item["type"] == "missing"
        for item in fleet.json()["detail"]
    )
