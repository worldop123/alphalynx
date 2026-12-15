"""新增商业化（套餐、支付订单、订阅、HWM 分成、多级返佣、经纪商返佣）与多渠道通知表。

Revision ID: 0009_commercialization_and_notifications
Revises: 0008_backtests_and_promotion
Create Date: 2026-12-14 02:30:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0009_commercialization_and_notifications"
down_revision: str | Sequence[str] | None = "0008_backtests_and_promotion"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "subscriptions",
    "payment_orders",
    "profit_share_accounts",
    "profit_share_settlements",
    "referral_commissions",
    "commission_withdrawals",
    "broker_rebate_records",
    "notification_preferences",
    "telegram_bindings",
    "notifications",
)


def upgrade() -> None:
    """创建商业化与通知模块全部表并启用 PostgreSQL 多租户 RLS。"""
    op.create_table(
        "plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("monthly_price_usdt", DecimalNumeric, nullable=False),
        sa.Column("annual_price_usdt", DecimalNumeric, nullable=False),
        sa.Column("billing_cycle_days", sa.Integer(), nullable=False),
        sa.Column("max_active_bots", sa.Integer(), nullable=False),
        sa.Column("daily_ai_quota", sa.Integer(), nullable=False),
        sa.Column("allowed_strategy_categories", sa.JSON(), nullable=False),
        sa.Column("max_backtest_days", sa.Integer(), nullable=False),
        sa.Column("backtest_concurrency", sa.Integer(), nullable=False),
        sa.Column("allow_live_trading", sa.Boolean(), nullable=False),
        sa.Column("allow_options", sa.Boolean(), nullable=False),
        sa.Column("allow_arbitrage", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("plan_code", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("grace_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("auto_renew", sa.Boolean(), nullable=False),
        sa.Column("last_reminded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "payment_orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("order_no", sa.String(length=64), nullable=False),
        sa.Column("plan_code", sa.String(length=32), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False),
        sa.Column("amount_usdt", DecimalNumeric, nullable=False),
        sa.Column("currency", sa.String(length=24), nullable=False),
        sa.Column("network", sa.String(length=24), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=128), nullable=True),
        sa.Column("pay_address", sa.String(length=180), nullable=True),
        sa.Column("checkout_url", sa.String(length=512), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("raw_webhook_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_no"),
        sa.UniqueConstraint("provider_payment_id"),
        sa.UniqueConstraint("idempotency_key"),
    )
    op.create_table(
        "profit_share_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("share_pct", DecimalNumeric, nullable=False),
        sa.Column("high_water_mark_usdt", DecimalNumeric, nullable=False),
        sa.Column("last_settled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_profit_share_user"),
    )
    op.create_table(
        "profit_share_settlements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("previous_hwm_usdt", DecimalNumeric, nullable=False),
        sa.Column("new_hwm_usdt", DecimalNumeric, nullable=False),
        sa.Column("equity_snapshot_usdt", DecimalNumeric, nullable=False),
        sa.Column("profit_above_hwm_usdt", DecimalNumeric, nullable=False),
        sa.Column("share_pct", DecimalNumeric, nullable=False),
        sa.Column("fee_due_usdt", DecimalNumeric, nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("settled_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "referral_configs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("rate_pct", DecimalNumeric, nullable=False),
        sa.Column("freeze_days", sa.Integer(), nullable=False),
        sa.Column("min_withdraw_usdt", DecimalNumeric, nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("level"),
    )
    op.create_table(
        "referral_commissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("beneficiary_user_id", sa.Uuid(), nullable=False),
        sa.Column("source_user_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.Integer(), nullable=False),
        sa.Column("commission_rate_pct", DecimalNumeric, nullable=False),
        sa.Column("amount_usdt", DecimalNumeric, nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("unlock_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "order_id", "beneficiary_user_id", "level", name="uq_comm_order_user_lvl"
        ),
    )
    op.create_table(
        "commission_withdrawals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("amount_usdt", DecimalNumeric, nullable=False),
        sa.Column("network", sa.String(length=24), nullable=False),
        sa.Column("wallet_address", sa.String(length=180), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tx_hash", sa.String(length=128), nullable=True),
        sa.Column("reject_reason", sa.String(length=300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "broker_rebate_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("broker_tag", sa.String(length=64), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("order_id", sa.String(length=128), nullable=False),
        sa.Column("client_order_id", sa.String(length=128), nullable=True),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("notional_usdt", DecimalNumeric, nullable=False),
        sa.Column("fee_usdt", DecimalNumeric, nullable=False),
        sa.Column("estimated_rebate_usdt", DecimalNumeric, nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "notification_preferences",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("target_config_json", sa.JSON(), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "event_type", "channel", name="uq_notif_pref_user_evt_ch"),
    )
    op.create_table(
        "telegram_bindings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("chat_id", sa.String(length=64), nullable=True),
        sa.Column("username", sa.String(length=80), nullable=True),
        sa.Column("bind_code", sa.String(length=32), nullable=False),
        sa.Column("is_verified", sa.Boolean(), nullable=False),
        sa.Column("pending_confirm_cmd", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", name="uq_tg_binding_user"),
        sa.UniqueConstraint("chat_id"),
        sa.UniqueConstraint("bind_code"),
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("dedup_key", sa.String(length=128), nullable=False),
        sa.Column("merged_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    for tbl in _RLS_TABLES:
        for stmt in generate_enable_rls_sql(tbl):
            op.execute(stmt)


def downgrade() -> None:
    """回滚商业化与通知模块全部表与 RLS 策略。"""
    for tbl in reversed(_RLS_TABLES):
        for stmt in generate_disable_rls_sql(tbl):
            op.execute(stmt)

    op.drop_table("notifications")
    op.drop_table("telegram_bindings")
    op.drop_table("notification_preferences")
    op.drop_table("broker_rebate_records")
    op.drop_table("commission_withdrawals")
    op.drop_table("referral_commissions")
    op.drop_table("referral_configs")
    op.drop_table("profit_share_settlements")
    op.drop_table("profit_share_accounts")
    op.drop_table("payment_orders")
    op.drop_table("subscriptions")
    op.drop_table("plans")
