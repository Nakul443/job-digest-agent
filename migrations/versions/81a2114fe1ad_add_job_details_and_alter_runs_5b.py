"""add_job_details_and_alter_runs_5b

Revision ID: 81a2114fe1ad
Revises: c5c9b6587b5c
Create Date: 2026-12-20 17:21:11.989414

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "81a2114fe1ad"
down_revision: Union[str, Sequence[str], None] = "c5c9b6587b5c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. Add fetch counter columns to runs
    op.add_column(
        "runs",
        sa.Column("details_fetched", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "runs",
        sa.Column(
            "details_unavailable", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "runs",
        sa.Column("details_expired", sa.Integer(), nullable=False, server_default="0"),
    )

    # 2. Create job_details table
    op.create_table(
        "job_details",
        sa.Column("id", sa.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "job_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("detail_status", sa.Text(), nullable=False),
        sa.Column("description_text", sa.Text(), nullable=True),
        sa.Column("final_link", sa.Text(), nullable=True),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("source_used", sa.Text(), nullable=True),
        sa.Column("fetch_method", sa.Text(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "fetched_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_job_details_user_id", "job_details", ["user_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_job_details_user_id", table_name="job_details")
    op.drop_table("job_details")
    op.drop_column("runs", "details_expired")
    op.drop_column("runs", "details_unavailable")
    op.drop_column("runs", "details_fetched")
