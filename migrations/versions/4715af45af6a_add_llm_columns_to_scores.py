"""add_llm_columns_to_scores

Revision ID: 4715af45af6a
Revises: 46daa0f133d6
Create Date: 2026-12-20 03:39:06.229170

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "4715af45af6a"
down_revision: Union[str, Sequence[str], None] = "46daa0f133d6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("scores", sa.Column("rule_score", sa.Integer(), nullable=True))
    op.add_column("scores", sa.Column("llm_score", sa.Integer(), nullable=True))
    op.add_column("scores", sa.Column("missing_skills", sa.JSON(), nullable=True))
    op.add_column("scores", sa.Column("llm_provider", sa.Text(), nullable=True))
    op.add_column("scores", sa.Column("llm_model", sa.Text(), nullable=True))
    op.add_column(
        "scores",
        sa.Column("llm_status", sa.Text(), server_default="not_run", nullable=False),
    )

    # Backfill rule_score from score where scored_by = 'rules-v1'
    op.execute(
        "UPDATE scores SET rule_score = score WHERE scored_by = 'rules-v1' AND rule_score IS NULL"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("scores", "llm_status")
    op.drop_column("scores", "llm_model")
    op.drop_column("scores", "llm_provider")
    op.drop_column("scores", "missing_skills")
    op.drop_column("scores", "llm_score")
    op.drop_column("scores", "rule_score")
