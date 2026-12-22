"""The application tracker.

Creates only the tables that are missing, so a database made before migrations existed (by
``create_all``) is taken over as it is.

Revision ID: job_apply_0001
Revises:
Created: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "job_apply_0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "applications" not in existing:
        op.create_table(
            "applications",
            sa.Column("job_id", sa.String(200), primary_key=True),
            sa.Column("company", sa.Text(), nullable=False),
            sa.Column("title", sa.Text(), nullable=False),
            sa.Column("url", sa.Text(), nullable=False),
            sa.Column("fit", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("approval_id", sa.String(32)),
            sa.Column("problems", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.String(40), nullable=False),
            sa.Column("submitted_at", sa.String(40)),
            sa.Column("submitted_to", sa.Text()),
        )


def downgrade() -> None:
    op.drop_table("applications")
