"""新增 V2 扩展表：Terminal / Guard / IF->THEN / WebPush / Hub / 白标 / AI 套件 / 开放 API。

Revision ID: 0010_v2_modules
Revises: 0009_commercialization_and_notifications
Create Date: 2026-12-14 04:10:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0010_v2_modules"
down_revision: str | Sequence[str] | None = "0009_commercialization_and_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RLS_TABLES = (
    "terminal_orders",
    "guard_rules",
    "guard_events",
    "automation_rules",
    "automation_logs",
    "web_push_subscriptions",
    "hub_strategy_subscriptions",
    "copy_follow_configs",
    "hub_reviews",
    "competition_entries",
    "ai_briefings",
    "visual_strategy_blueprints",
    "platform_api_keys",
    "trade_journal_entries",
)


def upgrade() -> None:
    """扩展 tenants 白标字段并创建 V2 全量业务表与 PostgreSQL RLS 策略。"""
    with op.batch_alter_table("tenants") as batch:
        batch.add_column(sa.Column("custom_domain", sa.String(length=255), nullable=True))
        batch.add_column(
            sa.Column("ssl_auto_issued", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch.add_column(sa.Column("brand_name", sa.String(length=120), nullable=True))
        batch.add_column(sa.Column("logo_url", sa.String(length=512), nullable=True))
        batch.add_column(sa.Column("theme_config_json", sa.JSON(), nullable=False))
        batch.add_column(sa.Column("landing_copy_json", sa.JSON(), nullable=False))
        batch.add_column(sa.Column("email_templates_json", sa.JSON(), nullable=False))
        batch.add_column(sa.Column("telegram_bot_username", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("telegram_bot_token_enc", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("support_url", sa.String(length=512), nullable=True))
        batch.add_column(sa.Column("custom_plans_json", sa.JSON(), nullable=False))
        batch.add_column(sa.Column("revenue_share_pct", DecimalNumeric, nullable=False))
        batch.create_unique_constraint("uq_tenants_custom_domain", ["custom_domain"])

    op.create_table(
        "terminal_orders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "exchange_account_id",
            sa.Uuid(),
            sa.ForeignKey("exchange_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("split_group_id", sa.String(length=64), nullable=True),
        sa.Column("client_order_id", sa.String(length=80), nullable=False),
        sa.Column("exchange_order_id", sa.String(length=120), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("env", sa.String(length=16), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("order_type", sa.String(length=24), nullable=False),
        sa.Column("quantity", DecimalNumeric, nullable=False),
        sa.Column("price", DecimalNumeric, nullable=True),
        sa.Column("stop_price", DecimalNumeric, nullable=True),
        sa.Column("tp1_price", DecimalNumeric, nullable=True),
        sa.Column("tp1_ratio_pct", DecimalNumeric, nullable=False),
        sa.Column("tp2_price", DecimalNumeric, nullable=True),
        sa.Column("tp2_ratio_pct", DecimalNumeric, nullable=False),
        sa.Column("trailing_stop_pct", DecimalNumeric, nullable=True),
        sa.Column("sl_price", DecimalNumeric, nullable=True),
        sa.Column("estimated_liq_price", DecimalNumeric, nullable=True),
        sa.Column("estimated_margin_usdt", DecimalNumeric, nullable=False),
        sa.Column("max_loss_usdt", DecimalNumeric, nullable=False),
        sa.Column("leverage", DecimalNumeric, nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("risk_decision", sa.String(length=24), nullable=False),
        sa.Column("risk_reason", sa.String(length=300), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("client_order_id", name="uq_terminal_orders_cid"),
    )

    op.create_table(
        "guard_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=True),
        sa.Column("symbol", sa.String(length=64), nullable=True),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("is_default", sa.Boolean(), nullable=False),
        sa.Column("sl_mode", sa.String(length=24), nullable=False),
        sa.Column("sl_value", DecimalNumeric, nullable=False),
        sa.Column("tp_pct", DecimalNumeric, nullable=True),
        sa.Column("trailing_tp_pct", DecimalNumeric, nullable=True),
        sa.Column("breakeven_trigger_pct", DecimalNumeric, nullable=True),
        sa.Column("liq_alert_pct", DecimalNumeric, nullable=False),
        sa.Column("liq_auto_reduce_pct", DecimalNumeric, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "guard_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "rule_id",
            sa.Uuid(),
            sa.ForeignKey("guard_rules.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("exchange_account_id", sa.Uuid(), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("action_type", sa.String(length=48), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "automation_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("condition_tree_json", sa.JSON(), nullable=False),
        sa.Column("action_type", sa.String(length=48), nullable=False),
        sa.Column("action_params_json", sa.JSON(), nullable=False),
        sa.Column("cooldown_seconds", sa.Integer(), nullable=False),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "automation_logs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "rule_id",
            sa.Uuid(),
            sa.ForeignKey("automation_rules.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("risk_decision", sa.String(length=24), nullable=False),
        sa.Column("matched_snapshot_json", sa.JSON(), nullable=False),
        sa.Column("action_result_json", sa.JSON(), nullable=False),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "macro_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("code", sa.String(length=48), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("country", sa.String(length=16), nullable=False),
        sa.Column("impact_level", sa.String(length=16), nullable=False),
        sa.Column("event_time_utc", sa.DateTime(timezone=True), nullable=False),
        sa.Column("forecast", sa.String(length=40), nullable=True),
        sa.Column("previous", sa.String(length=40), nullable=True),
        sa.Column("actual", sa.String(length=40), nullable=True),
        sa.Column("source", sa.String(length=48), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "web_push_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint", sa.String(length=600), nullable=False),
        sa.Column("p256dh", sa.String(length=256), nullable=False),
        sa.Column("auth", sa.String(length=128), nullable=False),
        sa.Column("user_agent", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("endpoint", name="uq_web_push_endpoint"),
    )

    op.create_table(
        "hub_strategy_listings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "creator_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "bot_id",
            sa.Uuid(),
            sa.ForeignKey("bots.id", ondelete="CASCADE"),
            unique=True,
            nullable=False,
        ),
        sa.Column("strategy_code", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("summary", sa.String(length=600), nullable=False),
        sa.Column("hide_params", sa.Boolean(), nullable=False),
        sa.Column("monthly_price_usdt", DecimalNumeric, nullable=False),
        sa.Column("creator_share_pct", DecimalNumeric, nullable=False),
        sa.Column("verified_env", sa.String(length=16), nullable=False),
        sa.Column("verified_roi_pct", DecimalNumeric, nullable=False),
        sa.Column("verified_sharpe", DecimalNumeric, nullable=False),
        sa.Column("verified_max_drawdown_pct", DecimalNumeric, nullable=False),
        sa.Column("verified_running_days", sa.Integer(), nullable=False),
        sa.Column("followers_count", sa.Integer(), nullable=False),
        sa.Column("avg_rating", DecimalNumeric, nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "hub_strategy_subscriptions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "listing_id",
            sa.Uuid(),
            sa.ForeignKey("hub_strategy_listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("price_paid_usdt", DecimalNumeric, nullable=False),
        sa.Column("creator_payout_usdt", DecimalNumeric, nullable=False),
        sa.Column("platform_fee_usdt", DecimalNumeric, nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "listing_id", name="uq_hub_sub_user_listing"),
    )

    op.create_table(
        "copy_follow_configs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "listing_id",
            sa.Uuid(),
            sa.ForeignKey("hub_strategy_listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("leader_user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "exchange_account_id",
            sa.Uuid(),
            sa.ForeignKey("exchange_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("copy_ratio", DecimalNumeric, nullable=False),
        sa.Column("max_per_trade_usdt", DecimalNumeric, nullable=False),
        sa.Column("max_drawdown_pct", DecimalNumeric, nullable=False),
        sa.Column("peak_equity_usdt", DecimalNumeric, nullable=False),
        sa.Column("current_drawdown_pct", DecimalNumeric, nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "listing_id", name="uq_copy_follow_user_listing"),
    )

    op.create_table(
        "hub_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "listing_id",
            sa.Uuid(),
            sa.ForeignKey("hub_strategy_listings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("comment", sa.String(length=500), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "trading_competitions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("rules_json", sa.JSON(), nullable=False),
        sa.Column("prizes_json", sa.JSON(), nullable=False),
        sa.Column("allowed_exchanges_json", sa.JSON(), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "competition_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "competition_id",
            sa.Uuid(),
            sa.ForeignKey("trading_competitions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "exchange_account_id",
            sa.Uuid(),
            sa.ForeignKey("exchange_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("initial_equity_usdt", DecimalNumeric, nullable=False),
        sa.Column("current_equity_usdt", DecimalNumeric, nullable=False),
        sa.Column("roi_pct", DecimalNumeric, nullable=False),
        sa.Column("max_drawdown_pct", DecimalNumeric, nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("disqualified", sa.Boolean(), nullable=False),
        sa.Column("disqualify_reason", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("competition_id", "user_id", name="uq_comp_entry_comp_user"),
    )

    op.create_table(
        "hub_anti_cheat_flags",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("target_user_id", sa.Uuid(), nullable=False),
        sa.Column("flag_type", sa.String(length=48), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("evidence_json", sa.JSON(), nullable=False),
        sa.Column("resolved", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "ai_briefings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("period", sa.String(length=16), nullable=False),
        sa.Column("summary_md", sa.Text(), nullable=False),
        sa.Column("radar_highlights_json", sa.JSON(), nullable=False),
        sa.Column("personal_perf_json", sa.JSON(), nullable=False),
        sa.Column("delivered_channels_json", sa.JSON(), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "visual_strategy_blueprints",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False),
        sa.Column("blocks_json", sa.JSON(), nullable=False),
        sa.Column("compiled_config_json", sa.JSON(), nullable=False),
        sa.Column("last_backtest_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "platform_api_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("secret_envelope_json", sa.JSON(), nullable=False),
        sa.Column("scopes_json", sa.JSON(), nullable=False),
        sa.Column("rate_limit_per_min", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("key_id", name="uq_platform_api_keys_key_id"),
    )

    op.create_table(
        "trade_journal_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("fill_ref_id", sa.String(length=120), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("side", sa.String(length=16), nullable=False),
        sa.Column("strategy_code", sa.String(length=64), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("tags_json", sa.JSON(), nullable=False),
        sa.Column("screenshot_url", sa.String(length=512), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for tbl in _RLS_TABLES:
            for stmt in generate_enable_rls_sql(tbl):
                op.execute(stmt)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for tbl in reversed(_RLS_TABLES):
            for stmt in generate_disable_rls_sql(tbl):
                op.execute(stmt)
    for tbl in reversed(_RLS_TABLES):
        op.drop_table(tbl)
    for tbl in (
        "hub_anti_cheat_flags",
        "trading_competitions",
        "hub_strategy_listings",
        "macro_events",
    ):
        op.drop_table(tbl)
    with op.batch_alter_table("tenants") as batch:
        batch.drop_constraint("uq_tenants_custom_domain", type_="unique")
        for col in (
            "revenue_share_pct",
            "custom_plans_json",
            "support_url",
            "telegram_bot_token_enc",
            "telegram_bot_username",
            "email_templates_json",
            "landing_copy_json",
            "theme_config_json",
            "logo_url",
            "brand_name",
            "ssl_auto_issued",
            "custom_domain",
        ):
            batch.drop_column(col)
