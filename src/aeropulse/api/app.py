"""FastAPI application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import cast

from fastapi import FastAPI

from aeropulse.api.routes.system import router as system_router
from aeropulse.api.runtime import RuntimeResourcesFactory
from aeropulse.fleet.presentation.errors import register_fleet_exception_handlers
from aeropulse.fleet.presentation.routes import router as fleet_router
from aeropulse.platform.resources import create_runtime_resources
from aeropulse.settings import Settings, load_settings
from aeropulse.telemetry.presentation.routes import router as telemetry_router

API_SUMMARY = "Aircraft predictive maintenance, fleet health and telemetry ingestion platform"
API_DESCRIPTION = """
AeroPulse is a production-oriented engineering demonstrator for aircraft Fleet and
Prognostics & Health Management (PHM) capabilities.

The API exposes the Fleet foundation and synchronous Telemetry sample ingestion:

- register, retrieve, list, and retire Aircraft;
- register, retrieve, and list maintainable Equipment;
- enforce aircraft lifecycle and physical Equipment identity invariants;
- ingest immutable telemetry readings with producer UUID idempotency and fixed HTTP errors.

Later sprints will build health scoring, anomaly detection,
degradation/RUL analysis, maintenance recommendations, auditability, security,
observability, and cloud deployment on top of this foundation.

**Important:** AeroPulse uses synthetic/public engineering data and is not a certified
airworthiness, flight-safety, or maintenance-decision system.
"""
OPENAPI_TAGS = [
    {
        "name": "aircraft",
        "description": ("Aircraft identity, Fleet retrieval, and explicit lifecycle operations."),
    },
    {
        "name": "equipment",
        "description": (
            "Maintainable Equipment registration and retrieval scoped to Fleet Aircraft."
        ),
    },
    {
        "name": "telemetry",
        "description": "Synchronous ingestion of immutable, producer-identified telemetry samples.",
    },
]
SWAGGER_UI_PARAMETERS = {
    "deepLinking": True,
    "displayRequestDuration": True,
    "docExpansion": "list",
    "filter": True,
    "persistAuthorization": True,
    "tryItOutEnabled": True,
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create and release application-wide runtime resources."""
    settings = cast(Settings, app.state.settings)
    resources_factory = cast(
        RuntimeResourcesFactory,
        app.state.runtime_resources_factory,
    )
    resources = resources_factory(settings)
    app.state.runtime_resources = resources

    try:
        yield
    finally:
        app.state.runtime_resources = None
        await resources.close()


def create_app(
    settings: Settings | None = None,
    runtime_resources_factory: RuntimeResourcesFactory = create_runtime_resources,
) -> FastAPI:
    """Create a configured AeroPulse FastAPI application."""
    resolved_settings = settings or load_settings()

    app = FastAPI(
        title=resolved_settings.app_name,
        summary=API_SUMMARY,
        description=API_DESCRIPTION,
        version=version("aeropulse"),
        debug=resolved_settings.debug,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        openapi_tags=OPENAPI_TAGS,
        license_info={
            "name": "MIT",
            "identifier": "MIT",
        },
        swagger_ui_parameters=SWAGGER_UI_PARAMETERS,
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.runtime_resources = None
    app.state.runtime_resources_factory = runtime_resources_factory

    register_fleet_exception_handlers(app)
    app.include_router(system_router)
    app.include_router(fleet_router)
    app.include_router(telemetry_router)

    # FastAPI omits None values when encoding OpenAPI. The telemetry wire contract
    # requires explicit nulls in its examples, so restore them in this operation only.
    schema = app.openapi()
    operation = schema["paths"]["/api/v1/telemetry/samples"]["post"]
    examples_by_code = {
        "unsupported_media_type": None,
        "telemetry_sample_too_large": None,
        "invalid_telemetry_sample": None,
        "equipment_not_found": "equipment_id",
        "equipment_reference_unavailable": "equipment_id",
        "sample_identity_conflict": "sample_id",
        "telemetry_ingestion_failed": None,
    }
    for response in operation["responses"].values():
        examples = response.get("content", {}).get("application/json", {}).get("examples", {})
        for name, field in examples_by_code.items():
            example = examples.get(name)
            if example is not None:
                example["value"]["error"]["field"] = field
    app.openapi_schema = schema
    return app
