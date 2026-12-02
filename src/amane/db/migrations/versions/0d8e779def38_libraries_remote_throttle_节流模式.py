"""libraries remote_throttle 节流模式

Revision ID: 0d8e779def38
Revises: e23ae9ca4a36
Create Date: 2026-12-02 17:40:31.665991
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0d8e779def38"
down_revision: str | None = "e23ae9ca4a36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "libraries",
        sa.Column(
            "remote_throttle",
            sa.Enum("AUTO", "ON", "OFF", name="remotethrottlemode"),
            nullable=False,
            server_default="AUTO",
        ),
    )


def downgrade() -> None:
    op.drop_column("libraries", "remote_throttle")
