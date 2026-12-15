"""新增 backtests 完整回测报告表与 bots 上线门槛字段。

Revision ID: 0008_backtests_and_promotion
Revises: 0007_trading_modes_and_risk_events
Create Date: 2026-12-14 01:45:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0008_backtests_and_promotion"
down_revision: str | Sequence[str] | None = "0007_trading_modes_and_risk_events"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建 backtests 表（含 RLS）并扩展 bots 上线门槛字段。"""
    op.create_table(
        "backtests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("strategy_code", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("total_return_pct", DecimalNumeric, nullable=False),
        sa.Column("annualized_return_pct", DecimalNumeric, nullable=False),
        sa.Column("max_drawdown_pct", DecimalNumeric, nullable=False),
        sa.Column("max_drawdown_duration_hours", DecimalNumeric, nullable=False),
        sa.Column("sharpe_ratio", DecimalNumeric, nullable=False),
        sa.Column("sortino_ratio", DecimalNumeric, nullable=False),
        sa.Column("calmar_ratio", DecimalNumeric, nullable=False),
        sa.Column("win_rate_pct", DecimalNumeric, nullable=False),
        sa.Column("profit_factor", DecimalNumeric, nullable=False),
        sa.Column("total_trades", sa.Integer(), nullable=False),
        sa.Column("avg_holding_hours", DecimalNumeric, nullable=False),
        sa.Column("fee_ratio_pct", DecimalNumeric, nullable=False),
        sa.Column("funding_income_usdt", DecimalNumeric, nullable=False),
        sa.Column("robustness_score", DecimalNumeric, nullable=True),
        sa.Column("equity_curve_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("drawdown_curve_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("monthly_returns_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("trades_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("robustness_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("metrics_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["backtest_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("job_id"),
    )
    op.create_index("ix_backtests_tenant_id", "backtests", ["tenant_id"])
    op.create_index("ix_backtests_user_id", "backtests", ["user_id"])

    for stmt in generate_enable_rls_sql("backtests"):
        op.execute(stmt)

    op.add_column("bots", sa.Column("latest_backtest_id", sa.Uuid(), nullable=True))
    op.add_column("bots", sa.Column("paper_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "bots",
        sa.Column("promotion_risk_acknowledged_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    """回滚 bots 新增列与 backtests 表。"""
    op.drop_column("bots", "promotion_risk_acknowledged_at")
    op.drop_column("bots", "paper_started_at")
    op.drop_column("bots", "latest_backtest_id")
    for stmt in generate_disable_rls_sql("backtests"):
        op.execute(stmt)
    op.drop_table("backtests")
