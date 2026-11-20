"""create scan_jobs table

Revision ID: 88f0db10ad5a
Revises: 590b83a6d666
Create Date: 2026-11-21 02:57:41.240965
"""

from collections.abc import Sequence

import sqlalchemy as sa
import sqlmodel
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "88f0db10ad5a"
down_revision: str | None = "590b83a6d666"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 自检剔除 autogenerate 反射噪声: ix_metadata_number 的表达式索引差异与 tasks/schedules 的
    # StrEnum 类型差异均为 SQLite 反射极限, 非模型真实变化, 不进本迁移 (先例 531c3d50feb0/590b83a6d666).
    op.create_table(
        "scan_jobs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("library_id", sa.Integer(), nullable=False),
        sa.Column("paths", sa.JSON(), nullable=False),
        sa.Column("recursive", sa.Boolean(), nullable=True),
        sa.Column("patterns", sa.JSON(), nullable=True),
        sa.Column("scrape_pending", sa.Boolean(), nullable=False),
        sa.Column("use_cache", sa.JSON(), nullable=False),
        sa.Column("last_run_task_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.Column("updated_at", sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.ForeignKeyConstraint(["library_id"], ["libraries.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_scan_jobs_last_run_task_id"), "scan_jobs", ["last_run_task_id"], unique=False)
    op.create_index(op.f("ix_scan_jobs_library_id"), "scan_jobs", ["library_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_scan_jobs_library_id"), table_name="scan_jobs")
    op.drop_index(op.f("ix_scan_jobs_last_run_task_id"), table_name="scan_jobs")
    op.drop_table("scan_jobs")
