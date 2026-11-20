"""add library exclude_dirs

Revision ID: 590b83a6d666
Revises: 531c3d50feb0
Create Date: 2026-11-21 02:25:28.436572
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "590b83a6d666"
down_revision: str | None = "531c3d50feb0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 自检剔除 autogenerate 反射噪声: ix_metadata_number 的表达式索引差异与 tasks/schedules 的
    # StrEnum 类型差异均为 SQLite 反射极限, 非模型真实变化, 不进本迁移 (先例 531c3d50feb0).
    # ADD COLUMN 不重建表; JSON 列以 server_default 写入既有行, 与 blacklist_patterns 同型.
    op.add_column("libraries", sa.Column("exclude_dirs", sa.JSON(), nullable=False, server_default=sa.text("'[]'")))


def downgrade() -> None:
    op.drop_column("libraries", "exclude_dirs")
