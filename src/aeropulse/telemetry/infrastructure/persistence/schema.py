"""Telemetry-owned table registered alongside Fleet at the composition boundary."""

import sqlalchemy as sa
from sqlalchemy.schema import conv

from aeropulse.platform.database import metadata

EQUIPMENT_FK = "fk_telemetry_sample_equipment_id_equipment"

telemetry_sample_table = sa.Table(
    "telemetry_sample",
    metadata,
    sa.Column("id", sa.Uuid(), nullable=False),
    sa.Column("equipment_id", sa.Uuid(), nullable=False),
    sa.Column("metric", sa.String(64), nullable=False),
    sa.Column("value", sa.Double(), nullable=False),
    sa.Column("unit", sa.String(24), nullable=False),
    sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("id", name=conv("pk_telemetry_sample")),
    sa.ForeignKeyConstraint(
        ["equipment_id"],
        ["equipment.id"],
        ondelete="RESTRICT",
        name=conv(EQUIPMENT_FK),
    ),
    sa.CheckConstraint(
        """metric COLLATE "C" ~ '^[a-z][a-z0-9_]*$'""",
        name=conv("ck_telemetry_sample_metric"),
    ),
    sa.CheckConstraint(
        "unit <> '' AND unit = btrim(unit) "
        r"""AND unit COLLATE "C" !~ '[\x01-\x1f\x7f]'""",
        name=conv("ck_telemetry_sample_unit"),
    ),
    sa.CheckConstraint(
        "value > '-Infinity'::float8 AND value < 'Infinity'::float8",
        name=conv("ck_telemetry_sample_value"),
    ),
    sa.CheckConstraint("isfinite(observed_at)", name=conv("ck_telemetry_sample_observed_at")),
)
