"""补齐缺失的 7 张雷达与 AI 业务表、TimescaleDB 超表策略、漏配 RLS 与极限模式 DB 约束。

Revision ID: 0011_missing_tables_rls
Revises: 0010_v2_modules
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0011_missing_tables_rls"
down_revision: str | None = "0010_v2_modules"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MISSING_RLS_TABLES = (
    "radar_filters",
    "radar_risk_acks",
    "ai_calls",
    "ai_decisions",
    "hub_strategy_listings",
    "payment_orders",
    "broker_rebate_records",
)


def upgrade() -> None:
    op.create_table(
        "radar_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("opportunity_type", sa.String(length=32), nullable=False),
        sa.Column("score", sa.Numeric(36, 18), nullable=False),
        sa.Column("price", sa.Numeric(36, 18), nullable=False),
        sa.Column("factors_json", sa.JSON(), nullable=False),
        sa.Column("return_1h_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("return_4h_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("return_24h_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("outcome_evaluated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", "captured_at"),
    )
    op.create_index(
        "ix_radar_snapshots_lookup", "radar_snapshots", ["exchange", "symbol", "captured_at"]
    )
    op.create_index(
        "ix_radar_snapshots_type_time", "radar_snapshots", ["opportunity_type", "captured_at"]
    )

    op.create_table(
        "radar_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("opportunity_type", sa.String(length=32), nullable=True),
        sa.Column("prev_score", sa.Numeric(36, 18), nullable=True),
        sa.Column("new_score", sa.Numeric(36, 18), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_radar_events_time", "radar_events", ["occurred_at"])
    op.create_index("ix_radar_events_sym_type", "radar_events", ["symbol", "event_type"])

    op.create_table(
        "radar_filters",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("condition_tree_json", sa.JSON(), nullable=False),
        sa.Column("notify_enabled", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("last_matched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_radar_filters_tenant_id", "radar_filters", ["tenant_id"])
    op.create_index("ix_radar_filters_user_id", "radar_filters", ["user_id"])

    op.create_table(
        "radar_risk_acks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("opportunity_type", sa.String(length=32), nullable=False),
        sa.Column("risk_version", sa.String(length=32), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_radar_risk_acks_tenant_id", "radar_risk_acks", ["tenant_id"])
    op.create_index("ix_radar_risk_acks_user_id", "radar_risk_acks", ["user_id"])

    op.create_table(
        "ai_prompt_templates",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("agent_role", sa.String(length=48), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_role", "version", name="uq_ai_prompt_role_version"),
    )
    op.create_index("ix_ai_prompt_active", "ai_prompt_templates", ["agent_role", "is_active"])

    op.create_table(
        "ai_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("model", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=48), nullable=False),
        sa.Column("agent_role", sa.String(length=48), nullable=False),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False),
        sa.Column("completion_tokens", sa.Integer(), nullable=False),
        sa.Column("total_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(36, 18), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("called_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_calls_user_time", "ai_calls", ["user_id", "called_at"])
    op.create_index("ix_ai_calls_provider_model", "ai_calls", ["provider", "model"])

    op.create_table(
        "ai_decisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("bot_id", sa.Uuid(), nullable=True),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("regime", sa.String(length=24), nullable=False),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("confidence", sa.Numeric(36, 18), nullable=False),
        sa.Column("summary_hash", sa.String(length=64), nullable=False),
        sa.Column("input_summary_json", sa.JSON(), nullable=False),
        sa.Column("expert_opinions_json", sa.JSON(), nullable=False),
        sa.Column("final_decision_json", sa.JSON(), nullable=False),
        sa.Column("prompt_versions_json", sa.JSON(), nullable=False),
        sa.Column("risk_decision", sa.String(length=24), nullable=False),
        sa.Column("risk_reason", sa.Text(), nullable=False),
        sa.Column("fallback_triggered", sa.Boolean(), nullable=False),
        sa.Column("post_trade_pnl_usdt", sa.Numeric(36, 18), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["bot_id"], ["bots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ai_decisions_user_time", "ai_decisions", ["user_id", "decided_at"])
    op.create_index("ix_ai_decisions_symbol", "ai_decisions", ["symbol", "decided_at"])

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(
            sa.text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb') THEN
                        PERFORM create_hypertable(
                            'radar_snapshots', 'captured_at',
                            chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE
                        );
                        ALTER TABLE radar_snapshots SET (
                            timescaledb.compress,
                            timescaledb.compress_segmentby = 'exchange,symbol'
                        );
                        PERFORM add_compression_policy('radar_snapshots', INTERVAL '7 days', if_not_exists => TRUE);
                        PERFORM add_retention_policy('radar_snapshots', INTERVAL '90 days', if_not_exists => TRUE);
                    END IF;
                END $$;
                """
            )
        )
        for tbl in _MISSING_RLS_TABLES:
            for stmt in generate_enable_rls_sql(tbl):
                op.execute(sa.text(stmt))

        op.create_check_constraint(
            "ck_tm_extreme_max_equity_200",
            "trading_modes",
            "mode <> 'extreme' OR max_equity_usdt IS NULL OR max_equity_usdt <= 200",
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_constraint("ck_tm_extreme_max_equity_200", "trading_modes", type_="check")
        for tbl in reversed(_MISSING_RLS_TABLES):
            for stmt in generate_disable_rls_sql(tbl):
                op.execute(sa.text(stmt))
    op.drop_table("ai_decisions")
    op.drop_table("ai_calls")
    op.drop_table("ai_prompt_templates")
    op.drop_table("radar_risk_acks")
    op.drop_table("radar_filters")
    op.drop_table("radar_events")
    op.drop_table("radar_snapshots")
