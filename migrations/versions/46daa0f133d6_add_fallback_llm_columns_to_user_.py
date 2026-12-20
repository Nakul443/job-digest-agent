"""add_fallback_llm_columns_to_user_settings

Revision ID: 46daa0f133d6
Revises: 09f22e7c32fd
Create Date: 2026-12-20 02:41:01.513846

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "46daa0f133d6"
down_revision: Union[str, Sequence[str], None] = "09f22e7c32fd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "user_settings", sa.Column("fallback_llm_provider", sa.Text(), nullable=True)
    )
    op.add_column(
        "user_settings", sa.Column("fallback_llm_model", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("user_settings", "fallback_llm_model")
    op.drop_column("user_settings", "fallback_llm_provider")
