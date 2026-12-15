"""新增 扩展底座表：earn_scheme_configs、vaults、vault_ledger_entries 与 RLS。

Revision ID: 0012_vaults_earn_schemes
Revises: 0011_missing_tables_rls
Create Date: 2026-12-14 05:40:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0012_vaults_earn_schemes"
down_revision: str | None = "0011_missing_tables_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_E0_RLS_TABLES = ("vaults", "vault_ledger_entries")


def upgrade() -> None:
    op.create_table(
        "earn_scheme_configs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scheme_code", sa.String(length=48), nullable=False),
        sa.Column("tier_label", sa.String(length=16), nullable=False),
        sa.Column("label_zh", sa.String(length=80), nullable=False),
        sa.Column("base_trading_mode", sa.String(length=32), nullable=False),
        sa.Column("max_leverage", sa.Numeric(36, 18), nullable=False),
        sa.Column("risk_per_trade_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("daily_loss_limit_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("max_drawdown_limit_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("max_symbol_weight_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("max_net_exposure_deviation_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("min_liquidation_distance_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("min_equity_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("max_equity_usdt", sa.Numeric(36, 18), nullable=True),
        sa.Column("default_cooldown_days", sa.Integer(), nullable=False),
        sa.Column("min_cooldown_days", sa.Integer(), nullable=False),
        sa.Column("monthly_topup_limit", sa.Integer(), nullable=False),
        sa.Column("monthly_topup_max_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("default_sweep_multiplier", sa.Numeric(36, 18), nullable=False),
        sa.Column("default_lockbox_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("allowed_strategies_json", sa.JSON(), nullable=False),
        sa.Column("is_circuit_breaker_enabled", sa.Boolean(), nullable=False),
        sa.Column("enabled_by_default", sa.Boolean(), nullable=False),
        sa.Column("requires_risk_disclosure", sa.Boolean(), nullable=False),
        sa.Column("risk_sources_zh", sa.Text(), nullable=False),
        sa.Column("drawdown_boundary_zh", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "is_circuit_breaker_enabled = true",
            name="es_circuit_breakers_always_enabled",
        ),
        sa.CheckConstraint(
            "CAST(daily_loss_limit_pct AS NUMERIC) > 0 AND "
            "CAST(max_drawdown_limit_pct AS NUMERIC) > 0",
            name="es_positive_circuit_breaker_thresholds",
        ),
        sa.CheckConstraint("min_cooldown_days >= 3", name="es_min_cooldown_3_days"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scheme_code"),
    )

    op.create_table(
        "vaults",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("exchange_account_id", sa.Uuid(), nullable=True),
        sa.Column("parent_vault_id", sa.Uuid(), nullable=True),
        sa.Column("scheme_code", sa.String(length=48), nullable=False),
        sa.Column("isolation_mode", sa.String(length=32), nullable=False),
        sa.Column("subaccount_uid", sa.String(length=80), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("initial_principal_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("current_equity_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("peak_equity_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("daily_start_equity_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("daily_pnl_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("available_budget_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("realized_profit_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("lockbox_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("lockbox_locked_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("sweep_multiplier", sa.Numeric(36, 18), nullable=False),
        sa.Column("total_swept_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("barbell_rocket_ratio_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("safety_cushion_enabled", sa.Boolean(), nullable=False),
        sa.Column("safety_cushion_days", sa.Integer(), nullable=False),
        sa.Column("safety_cushion_profit_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cooldown_days", sa.Integer(), nullable=False),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("topup_month", sa.String(length=7), nullable=False),
        sa.Column("topup_count_month", sa.Integer(), nullable=False),
        sa.Column("topup_amount_month_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("risk_acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ai_persona", sa.String(length=48), nullable=True),
        sa.Column("autopilot_max_dd_pct", sa.Numeric(36, 18), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "CAST(lockbox_pct AS NUMERIC) >= 0 AND CAST(lockbox_pct AS NUMERIC) <= 80",
            name="vault_lockbox_pct_range",
        ),
        sa.CheckConstraint(
            "CAST(lockbox_locked_usdt AS NUMERIC) >= 0",
            name="vault_lockbox_non_negative",
        ),
        sa.CheckConstraint(
            "CAST(sweep_multiplier AS NUMERIC) >= 1.5 AND "
            "CAST(sweep_multiplier AS NUMERIC) <= 5",
            name="vault_sweep_multiplier_range",
        ),
        sa.CheckConstraint(
            "CAST(barbell_rocket_ratio_pct AS NUMERIC) >= 5 AND "
            "CAST(barbell_rocket_ratio_pct AS NUMERIC) <= 25",
            name="vault_barbell_ratio_range",
        ),
        sa.CheckConstraint("cooldown_days >= 3", name="vault_min_cooldown_3_days"),
        sa.ForeignKeyConstraint(
            ["exchange_account_id"], ["exchange_accounts.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["parent_vault_id"], ["vaults.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_vaults_tenant_id", "vaults", ["tenant_id"])
    op.create_index("ix_vaults_user_id", "vaults", ["user_id"])
    op.create_index("ix_vaults_user_scheme", "vaults", ["user_id", "scheme_code"])

    op.create_table(
        "vault_ledger_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("vault_id", sa.Uuid(), nullable=False),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column("amount_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("balance_after_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("lockbox_after_usdt", sa.Numeric(36, 18), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["vault_id"], ["vaults.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("vault_id", "idempotency_key", name="uq_vault_ledger_idem"),
    )
    op.create_index("ix_vault_ledger_tenant_id", "vault_ledger_entries", ["tenant_id"])
    op.create_index("ix_vault_ledger_user_id", "vault_ledger_entries", ["user_id"])
    op.create_index(
        "ix_vault_ledger_vault_time", "vault_ledger_entries", ["vault_id", "created_at"]
    )

    with op.batch_alter_table("bots") as batch_op:
        batch_op.add_column(sa.Column("vault_id", sa.Uuid(), nullable=True))
        batch_op.add_column(sa.Column("earn_scheme", sa.String(length=48), nullable=True))
        batch_op.create_foreign_key(
            "fk_bots_vault_id", "vaults", ["vault_id"], ["id"], ondelete="SET NULL"
        )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for tbl in _E0_RLS_TABLES:
            for stmt in generate_enable_rls_sql(tbl):
                op.execute(sa.text(stmt))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for tbl in reversed(_E0_RLS_TABLES):
            for stmt in generate_disable_rls_sql(tbl):
                op.execute(sa.text(stmt))

    with op.batch_alter_table("bots") as batch_op:
        batch_op.drop_constraint("fk_bots_vault_id", type_="foreignkey")
        batch_op.drop_column("earn_scheme")
        batch_op.drop_column("vault_id")
    op.drop_table("vault_ledger_entries")
    op.drop_table("vaults")
    op.drop_table("earn_scheme_configs")
