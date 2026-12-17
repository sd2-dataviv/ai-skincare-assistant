"""Optional import of past records from the Kaya app: visits.source / source_info, kaya_links, kaya_import_runs.

Revision ID: b3d7e9a1c524
Revises: a9c4e1b7d205
Create Date: 2026-11-11 15:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b3d7e9a1c524"
down_revision: Union[str, None] = "a9c4e1b7d205"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("visits", sa.Column("source", sa.String(20), nullable=False, server_default="app"))
    op.add_column("visits", sa.Column("source_info", postgresql.JSONB(), nullable=True))
    op.create_table(
        "kaya_links",
        sa.Column("kind", sa.String(20), primary_key=True),
        sa.Column("key", sa.String(120), primary_key=True),
        sa.Column("target_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_kaya_links_target_id", "kaya_links", ["target_id"])
    op.create_table(
        "kaya_import_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("dry_run", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("counts", postgresql.JSONB(), nullable=False),
        sa.Column("problems", postgresql.JSONB(), nullable=False),
        sa.Column("started_by_user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("kaya_import_runs")
    op.drop_index("ix_kaya_links_target_id", table_name="kaya_links")
    op.drop_table("kaya_links")
    op.drop_column("visits", "source_info")
    op.drop_column("visits", "source")
