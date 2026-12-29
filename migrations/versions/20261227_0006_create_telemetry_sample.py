"""Persist producer-identified telemetry samples."""

import sqlalchemy as sa
from alembic import op

revision = "20261227_0006"
down_revision = "20261101_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "telemetry_sample",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("equipment_id", sa.Uuid(), nullable=False),
        sa.Column("metric", sa.String(64), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("unit", sa.String(24), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_telemetry_sample")),
        sa.ForeignKeyConstraint(
            ["equipment_id"],
            ["equipment.id"],
            ondelete="RESTRICT",
            name=op.f("fk_telemetry_sample_equipment_id_equipment"),
        ),
        sa.CheckConstraint(
            """metric COLLATE "C" ~ '^[a-z][a-z0-9_]*$'""",
            name=op.f("ck_telemetry_sample_metric"),
        ),
        sa.CheckConstraint(
            "unit <> '' AND unit = btrim(unit) "
            r"""AND unit COLLATE "C" !~ '[\x01-\x1f\x7f]'""",
            name=op.f("ck_telemetry_sample_unit"),
        ),
        sa.CheckConstraint(
            "value > '-Infinity'::float8 AND value < 'Infinity'::float8",
            name=op.f("ck_telemetry_sample_value"),
        ),
        sa.CheckConstraint("isfinite(observed_at)", name=op.f("ck_telemetry_sample_observed_at")),
    )


def downgrade() -> None:
    """Dropping the table removes all sample history."""
    op.drop_table("telemetry_sample")
