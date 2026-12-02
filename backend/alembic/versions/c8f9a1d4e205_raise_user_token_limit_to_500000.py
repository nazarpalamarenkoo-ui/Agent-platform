"""raise default user token_limit to 500000

Revision ID: c8f9a1d4e205
Revises: bb3b2435b793
Create Date: 2026-12-01 20:51:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c8f9a1d4e205"
down_revision: Union[str, Sequence[str], None] = "bb3b2435b793"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Raise default token_limit to 500,000 and bump existing users below it."""
    op.alter_column(
        "users",
        "token_limit",
        existing_type=sa.Integer(),
        server_default=sa.text("500000"),
        existing_nullable=False,
    )
    op.execute(sa.text("UPDATE users SET token_limit = 500000 WHERE token_limit < 500000"))


def downgrade() -> None:
    """Restore previous server_default (100,000)."""
    op.alter_column(
        "users",
        "token_limit",
        existing_type=sa.Integer(),
        server_default=sa.text("100000"),
        existing_nullable=False,
    )
