"""add_attempts_and_stage_results_to_runs

Revision ID: c5c9b6587b5c
Revises: aeb35bdaf003
Create Date: 2026-12-20 13:30:06.364827

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c5c9b6587b5c"
down_revision: Union[str, Sequence[str], None] = "aeb35bdaf003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "runs",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "runs",
        sa.Column("stage_results", sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("runs", "stage_results")
    op.drop_column("runs", "attempts")
