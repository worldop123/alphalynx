"""新增每分钟权益快照表 equity_snapshots 及 PostgreSQL RLS / TimescaleDB 策略。

Revision ID: 0005_equity_snapshots
Revises: 0004_market_data_timescale
Create Date: 2026-12-14 00:55:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0005_equity_snapshots"
down_revision: str | Sequence[str] | None = "0004_market_data_timescale"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建 equity_snapshots 表并启用多租户 RLS 策略。"""
    op.create_table(
        "equity_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="account", nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=True),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("equity_usdt", DecimalNumeric(), nullable=False),
        sa.Column("unrealized_pnl_usdt", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("daily_pnl_usdt", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("margin_ratio_pct", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("min_liq_distance_pct", DecimalNumeric(), nullable=True),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["exchange_accounts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_equity_snapshots_user_time",
        "equity_snapshots",
        ["tenant_id", "user_id", "snapshot_at"],
        unique=False,
    )
    op.create_index(
        "ix_equity_snapshots_scope_time",
        "equity_snapshots",
        ["scope", "account_id", "bot_id", "snapshot_at"],
        unique=False,
    )
    for sql in generate_enable_rls_sql("equity_snapshots"):
        op.execute(sql)


def downgrade() -> None:
    """回滚删除 equity_snapshots 表与 RLS 策略。"""
    for sql in generate_disable_rls_sql("equity_snapshots"):
        op.execute(sql)
    op.drop_index("ix_equity_snapshots_scope_time", table_name="equity_snapshots")
    op.drop_index("ix_equity_snapshots_user_time", table_name="equity_snapshots")
    op.drop_table("equity_snapshots")
