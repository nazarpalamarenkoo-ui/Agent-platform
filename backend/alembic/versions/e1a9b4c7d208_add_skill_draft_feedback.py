"""add skill_draft_feedback table

Revision ID: e1a9b4c7d208
Revises: d4e7f2a9c103
Create Date: 2026-12-04 11:58:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "e1a9b4c7d208"
down_revision: Union[str, Sequence[str], None] = "d4e7f2a9c103"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "skill_draft_feedback",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("skill_id", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("grounded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("edit_distance_ratio", sa.Float(), nullable=True),
        sa.Column("draft_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("final_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["background_jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["skill_id"], ["skills.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_skill_draft_feedback_job_id", "skill_draft_feedback", ["job_id"])
    op.create_index("ix_skill_draft_feedback_user_id", "skill_draft_feedback", ["user_id"])
    op.create_index("ix_skill_draft_feedback_outcome", "skill_draft_feedback", ["outcome"])


def downgrade() -> None:
    op.drop_index("ix_skill_draft_feedback_outcome", table_name="skill_draft_feedback")
    op.drop_index("ix_skill_draft_feedback_user_id", table_name="skill_draft_feedback")
    op.drop_index("ix_skill_draft_feedback_job_id", table_name="skill_draft_feedback")
    op.drop_table("skill_draft_feedback")
