"""扩展 bots 运行统计字段，新增 orders/fills/positions_snapshots/bot_events/bot_logs 与 RLS。

Revision ID: 0006_core_bots_orders_logs
Revises: 0005_equity_snapshots
Create Date: 2026-12-14 01:10:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0006_core_bots_orders_logs"
down_revision: str | Sequence[str] | None = "0005_equity_snapshots"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_RLS_TABLES = (
    "orders",
    "fills",
    "positions_snapshots",
    "bot_events",
    "bot_logs",
)


def upgrade() -> None:
    """扩展 bots 表并新增核心订单、成交、快照、事件与日志表。"""
    op.add_column("bots", sa.Column("exchange_account_id", sa.Uuid(), nullable=True))
    op.add_column(
        "bots",
        sa.Column("mode", sa.String(length=24), server_default="paper", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("symbols_json", sa.JSON(), server_default="[]", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("realized_pnl_usdt", DecimalNumeric(), server_default="0", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("unrealized_pnl_usdt", DecimalNumeric(), server_default="0", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("total_fees_usdt", DecimalNumeric(), server_default="0", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("total_funding_usdt", DecimalNumeric(), server_default="0", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("total_return_pct", DecimalNumeric(), server_default="0", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("max_drawdown_pct", DecimalNumeric(), server_default="0", nullable=False),
    )
    op.add_column(
        "bots",
        sa.Column("strategy_state_json", sa.JSON(), server_default="{}", nullable=False),
    )
    op.create_foreign_key(
        "fk_bots_exchange_account_id",
        "bots",
        "exchange_accounts",
        ["exchange_account_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("exchange_account_id", sa.Uuid(), nullable=True),
        sa.Column("client_order_id", sa.String(length=80), nullable=False),
        sa.Column("exchange_order_id", sa.String(length=120), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("env", sa.String(length=16), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("order_type", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("amount", DecimalNumeric(), nullable=False),
        sa.Column("filled", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("price", DecimalNumeric(), nullable=True),
        sa.Column("avg_price", DecimalNumeric(), nullable=True),
        sa.Column("fee", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("fee_currency", sa.String(length=24), nullable=True),
        sa.Column("reduce_only", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("post_only", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("risk_approved", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("raw_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["exchange_account_id"], ["exchange_accounts.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("client_order_id", name="uq_orders_client_order_id"),
    )
    op.create_index("ix_orders_bot_created", "orders", ["bot_id", "created_at"], unique=False)
    op.create_index("ix_orders_exchange_order_id", "orders", ["exchange_order_id"], unique=False)

    op.create_table(
        "fills",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("exchange_trade_id", sa.String(length=128), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("price", DecimalNumeric(), nullable=False),
        sa.Column("amount", DecimalNumeric(), nullable=False),
        sa.Column("fee", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("fee_currency", sa.String(length=24), nullable=True),
        sa.Column("realized_pnl", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("funding_fee", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_fills_bot_executed", "fills", ["bot_id", "executed_at"], unique=False)

    op.create_table(
        "positions_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=False),
        sa.Column("exchange_account_id", sa.Uuid(), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("contracts", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("entry_price", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("mark_price", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("liquidation_price", DecimalNumeric(), nullable=True),
        sa.Column("leverage", DecimalNumeric(), server_default="1", nullable=False),
        sa.Column("unrealized_pnl", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("realized_pnl", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("total_fees", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("total_funding", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("equity_usdt", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("return_pct", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("max_drawdown_pct", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["exchange_account_id"], ["exchange_accounts.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_positions_snapshots_bot_time",
        "positions_snapshots",
        ["bot_id", "snapshot_at"],
        unique=False,
    )

    op.create_table(
        "bot_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("from_status", sa.String(length=24), nullable=True),
        sa.Column("to_status", sa.String(length=24), nullable=True),
        sa.Column("reason", sa.Text(), server_default="", nullable=False),
        sa.Column("payload_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bot_events_bot_time", "bot_events", ["bot_id", "occurred_at"], unique=False)

    op.create_table(
        "bot_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.String(length=16), server_default="INFO", nullable=False),
        sa.Column("logger_name", sa.String(length=80), server_default="bot_runner", nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("context_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("logged_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_bot_logs_bot_time", "bot_logs", ["bot_id", "logged_at"], unique=False)

    for tbl in _NEW_RLS_TABLES:
        for sql in generate_enable_rls_sql(tbl):
            op.execute(sql)


def downgrade() -> None:
    """回滚删除新增表及 bots 扩展字段。"""
    for tbl in reversed(_NEW_RLS_TABLES):
        for sql in generate_disable_rls_sql(tbl):
            op.execute(sql)
    op.drop_table("bot_logs")
    op.drop_table("bot_events")
    op.drop_table("positions_snapshots")
    op.drop_table("fills")
    op.drop_table("orders")

    op.drop_constraint("fk_bots_exchange_account_id", "bots", type_="foreignkey")
    for col in (
        "strategy_state_json",
        "max_drawdown_pct",
        "total_return_pct",
        "total_funding_usdt",
        "total_fees_usdt",
        "unrealized_pnl_usdt",
        "realized_pnl_usdt",
        "symbols_json",
        "mode",
        "exchange_account_id",
    ):
        op.drop_column("bots", col)
