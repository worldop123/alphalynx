"""初始多租户核心表结构与 PostgreSQL RLS 隔离策略。

Revision ID: 0001_initial_schema_rls
Revises:
Create Date: 2026-12-13 00:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.rls import (
    generate_disable_rls_sql,
    generate_enable_rls_sql,
)

revision: str = "0001_initial_schema_rls"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建全部核心业务表并启用 PostgreSQL RLS 策略。"""
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("plan_tier", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_tenants"),
        sa.UniqueConstraint("slug", name="uq_tenants_slug"),
    )

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("locale", sa.String(length=16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_admin", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name="fk_users_tenant_id_tenants", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )
    op.create_index("ix_users_tenant_id", "users", ["tenant_id"])

    op.create_table(
        "exchange_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("masked_api_key", sa.String(length=64), nullable=False),
        sa.Column("key_fingerprint", sa.String(length=128), nullable=False),
        sa.Column("encrypted_envelope", sa.JSON(), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("has_withdraw_permission", sa.Boolean(), nullable=False),
        sa.Column("ws_status", sa.String(length=32), nullable=False),
        sa.Column("last_reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "has_withdraw_permission = false",
            name="ck_exchange_credentials_no_withdraw_permission_allowed",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_exchange_credentials"),
        sa.UniqueConstraint(
            "tenant_id",
            "exchange",
            "environment",
            "key_fingerprint",
            name="uq_credential_fingerprint_per_tenant_env",
        ),
    )
    op.create_index("ix_exchange_credentials_tenant_id", "exchange_credentials", ["tenant_id"])
    op.create_index("ix_exchange_credentials_user_id", "exchange_credentials", ["user_id"])

    op.create_table(
        "trading_mode_profiles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("max_leverage", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("risk_per_trade_pct", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("daily_loss_limit_pct", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("max_drawdown_limit_pct", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("allowed_strategies", sa.JSON(), nullable=False),
        sa.Column("is_circuit_breaker_enabled", sa.Boolean(), nullable=False),
        sa.Column("extreme_risk_acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "is_circuit_breaker_enabled = true",
            name="ck_trading_mode_profiles_circuit_breakers_always_enabled",
        ),
        sa.CheckConstraint(
            "max_leverage >= 1", name="ck_trading_mode_profiles_positive_max_leverage"
        ),
        sa.CheckConstraint(
            "daily_loss_limit_pct > 0 AND max_drawdown_limit_pct > 0",
            name="ck_trading_mode_profiles_positive_circuit_breaker_thresholds",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_trading_mode_profiles"),
    )
    op.create_index("ix_trading_mode_profiles_tenant_id", "trading_mode_profiles", ["tenant_id"])
    op.create_index("ix_trading_mode_profiles_user_id", "trading_mode_profiles", ["user_id"])

    op.create_table(
        "bots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("credential_id", sa.Uuid(), nullable=False),
        sa.Column("profile_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("strategy_code", sa.String(length=64), nullable=False),
        sa.Column("trading_mode", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("strategy_params", sa.JSON(), nullable=False),
        sa.Column("allocated_equity_usdt", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("current_equity_usdt", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("peak_equity_usdt", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("daily_pnl_usdt", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["exchange_credentials.id"],
            name="fk_bots_credential_id_exchange_credentials",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["profile_id"],
            ["trading_mode_profiles.id"],
            name="fk_bots_profile_id_trading_mode_profiles",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_bots"),
    )
    op.create_index("ix_bots_tenant_id", "bots", ["tenant_id"])
    op.create_index("ix_bots_user_id", "bots", ["user_id"])

    op.create_table(
        "strategy_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("credential_id", sa.Uuid(), nullable=False),
        sa.Column("client_order_id", sa.String(length=80), nullable=False),
        sa.Column("exchange_order_id", sa.String(length=120), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("order_type", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("price", sa.Numeric(precision=36, scale=18), nullable=True),
        sa.Column("filled_quantity", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("avg_fill_price", sa.Numeric(precision=36, scale=18), nullable=True),
        sa.Column("fee_amount", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("fee_currency", sa.String(length=24), nullable=True),
        sa.Column("risk_token", sa.String(length=128), nullable=True),
        sa.Column("is_manual_sync", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["bot_id"], ["bots.id"], name="fk_strategy_orders_bot_id_bots", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["exchange_credentials.id"],
            name="fk_strategy_orders_credential_id_exchange_credentials",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_strategy_orders"),
        sa.UniqueConstraint("client_order_id", name="uq_strategy_orders_client_order_id"),
    )
    op.create_index("ix_strategy_orders_bot_created", "strategy_orders", ["bot_id", "created_at"])
    op.create_index(
        "ix_strategy_orders_exchange_order_id", "strategy_orders", ["exchange_order_id"]
    )
    op.create_index("ix_strategy_orders_tenant_id", "strategy_orders", ["tenant_id"])
    op.create_index("ix_strategy_orders_user_id", "strategy_orders", ["user_id"])

    op.create_table(
        "execution_fills",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("exchange_trade_id", sa.String(length=128), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("price", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("fee_amount", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("fee_currency", sa.String(length=24), nullable=True),
        sa.Column("realized_pnl", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["bot_id"], ["bots.id"], name="fk_execution_fills_bot_id_bots", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["strategy_orders.id"],
            name="fk_execution_fills_order_id_strategy_orders",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_execution_fills"),
    )
    op.create_index("ix_execution_fills_order_id", "execution_fills", ["order_id"])
    op.create_index("ix_execution_fills_tenant_id", "execution_fills", ["tenant_id"])
    op.create_index("ix_execution_fills_user_id", "execution_fills", ["user_id"])

    op.create_table(
        "position_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("credential_id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("environment", sa.String(length=16), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("entry_price", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("mark_price", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("liquidation_price", sa.Numeric(precision=36, scale=18), nullable=True),
        sa.Column("leverage", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("unrealized_pnl", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("margin_used", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["bot_id"], ["bots.id"], name="fk_position_snapshots_bot_id_bots", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["credential_id"],
            ["exchange_credentials.id"],
            name="fk_position_snapshots_credential_id_exchange_credentials",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_position_snapshots"),
    )
    op.create_index(
        "ix_position_snapshots_tenant_time", "position_snapshots", ["tenant_id", "snapshot_at"]
    )
    op.create_index("ix_position_snapshots_tenant_id", "position_snapshots", ["tenant_id"])
    op.create_index("ix_position_snapshots_user_id", "position_snapshots", ["user_id"])

    op.create_table(
        "risk_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("decision", sa.String(length=24), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("context_json", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["bot_id"], ["bots.id"], name="fk_risk_events_bot_id_bots", ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["strategy_orders.id"],
            name="fk_risk_events_order_id_strategy_orders",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_risk_events"),
    )
    op.create_index("ix_risk_events_tenant_id", "risk_events", ["tenant_id"])
    op.create_index("ix_risk_events_user_id", "risk_events", ["user_id"])

    op.create_table(
        "backtest_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("strategy_code", sa.String(length=64), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("initial_capital_usdt", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("progress_pct", sa.Integer(), nullable=False),
        sa.Column("params_json", sa.JSON(), nullable=False),
        sa.Column("metrics_json", sa.JSON(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_backtest_jobs"),
    )
    op.create_index("ix_backtest_jobs_tenant_id", "backtest_jobs", ["tenant_id"])
    op.create_index("ix_backtest_jobs_user_id", "backtest_jobs", ["user_id"])

    op.create_table(
        "radar_opportunities",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("opportunity_type", sa.String(length=32), nullable=False),
        sa.Column("score", sa.Numeric(precision=36, scale=18), nullable=False),
        sa.Column("l1_metrics_json", sa.JSON(), nullable=False),
        sa.Column("l2_metrics_json", sa.JSON(), nullable=False),
        sa.Column("ai_summary", sa.Text(), nullable=True),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_radar_opportunities"),
    )
    op.create_index("ix_radar_opportunities_tenant_id", "radar_opportunities", ["tenant_id"])
    op.create_index("ix_radar_opportunities_user_id", "radar_opportunities", ["user_id"])

    initial_rls_tables: tuple[str, ...] = (
        "users",
        "exchange_credentials",
        "trading_mode_profiles",
        "bots",
        "strategy_orders",
        "execution_fills",
        "position_snapshots",
        "risk_events",
        "backtest_jobs",
        "radar_opportunities",
    )

    # 为当前迁移创建的多租户表启用 PostgreSQL Row-Level Security（RLS）
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table_name in initial_rls_tables:
            for stmt in generate_enable_rls_sql(table_name):
                op.execute(stmt)


def downgrade() -> None:
    """移除 RLS 策略并回滚全部表。"""
    initial_rls_tables: tuple[str, ...] = (
        "users",
        "exchange_credentials",
        "trading_mode_profiles",
        "bots",
        "strategy_orders",
        "execution_fills",
        "position_snapshots",
        "risk_events",
        "backtest_jobs",
        "radar_opportunities",
    )
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table_name in initial_rls_tables:
            for stmt in generate_disable_rls_sql(table_name):
                op.execute(stmt)

    op.drop_table("radar_opportunities")
    op.drop_table("backtest_jobs")
    op.drop_table("risk_events")
    op.drop_table("position_snapshots")
    op.drop_table("execution_fills")
    op.drop_table("strategy_orders")
    op.drop_table("bots")
    op.drop_table("trading_mode_profiles")
    op.drop_table("exchange_credentials")
    op.drop_table("users")
    op.drop_table("tenants")
