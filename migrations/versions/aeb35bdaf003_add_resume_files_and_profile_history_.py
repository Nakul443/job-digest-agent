"""add_resume_files_and_profile_history_columns

Revision ID: aeb35bdaf003
Revises: 4715af45af6a
Create Date: 2026-12-20 11:58:45.413029

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "aeb35bdaf003"
down_revision: Union[str, Sequence[str], None] = "4715af45af6a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 1. Create resume_files table
    op.create_table(
        "resume_files",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("file_path", sa.Text(), nullable=False),
        sa.Column("original_name", sa.Text(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column(
            "is_current", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "sha256", name="uq_resume_files_user_id_sha256"),
    )
    op.create_index(
        "ix_resume_files_user_id", "resume_files", ["user_id"], unique=False
    )
    op.create_index(
        "uq_resume_files_user_id_is_current",
        "resume_files",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_current = true"),
    )

    # 2. Alter profiles table
    op.add_column("profiles", sa.Column("experience_entries", sa.JSON(), nullable=True))
    op.add_column("profiles", sa.Column("education", sa.JSON(), nullable=True))
    op.add_column("profiles", sa.Column("projects", sa.JSON(), nullable=True))
    op.add_column("profiles", sa.Column("links", sa.JSON(), nullable=True))
    op.add_column(
        "profiles",
        sa.Column("source", sa.Text(), nullable=False, server_default="manual"),
    )
    op.add_column("profiles", sa.Column("resume_file_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_profiles_resume_file_id",
        "profiles",
        "resume_files",
        ["resume_file_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("fk_profiles_resume_file_id", "profiles", type_="foreignkey")
    op.drop_column("profiles", "resume_file_id")
    op.drop_column("profiles", "source")
    op.drop_column("profiles", "links")
    op.drop_column("profiles", "projects")
    op.drop_column("profiles", "education")
    op.drop_column("profiles", "experience_entries")

    op.drop_index("uq_resume_files_user_id_is_current", table_name="resume_files")
    op.drop_index("ix_resume_files_user_id", table_name="resume_files")
    op.drop_table("resume_files")
