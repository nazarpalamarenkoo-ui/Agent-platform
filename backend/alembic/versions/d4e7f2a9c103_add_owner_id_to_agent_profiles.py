"""add owner_id to agent_profiles

Revision ID: d4e7f2a9c103
Revises: c8f9a1d4e205
Create Date: 2026-12-01 21:27:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d4e7f2a9c103"
down_revision: Union[str, Sequence[str], None] = "c8f9a1d4e205"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add nullable owner_id FK to agent_profiles so private profiles are scoped to their creator."""
    op.add_column(
        "agent_profiles",
        sa.Column(
            "owner_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.create_index("ix_agent_profiles_owner_id", "agent_profiles", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_agent_profiles_owner_id", table_name="agent_profiles")
    op.drop_column("agent_profiles", "owner_id")
