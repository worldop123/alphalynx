"""PostgreSQL Row-Level Security (RLS) 策略生成与管理辅助函数。"""

import re

# 仅按 tenant_id 隔离的表（如租户下用户表、管理员视角或跨用户邀请关系）
TENANT_ONLY_RLS_TABLES: tuple[str, ...] = (
    "users",
    "invitations",
    "audit_logs",
    "login_logs",
    "user_roles",
    "radar_opportunities",
    "hub_strategy_listings",
)

# 严格按 tenant_id + app.current_user_id 双重隔离的业务表（超级管理员/运营/客服可通过角色显式审计）
USER_AND_TENANT_RLS_TABLES: tuple[str, ...] = (
    "user_profiles",
    "devices",
    "refresh_tokens",
    "exchange_credentials",
    "exchange_accounts",
    "trading_mode_profiles",
    "bots",
    "strategy_orders",
    "execution_fills",
    "position_snapshots",
    "equity_snapshots",
    "orders",
    "fills",
    "positions_snapshots",
    "bot_events",
    "bot_logs",
    "risk_events",
    "backtest_jobs",
    "backtests",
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
    "radar_filters",
    "radar_risk_acks",
    "ai_calls",
    "ai_decisions",
    "vaults",
    "vault_ledger_entries",
)

# 所有受多租户 RLS 保护的业务表清单
TENANT_SCOPED_TABLES: tuple[str, ...] = TENANT_ONLY_RLS_TABLES + USER_AND_TENANT_RLS_TABLES

_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")


def _validate_table_name(table_name: str) -> str:
    """校验 SQL 表标识符，防止拼接注入。"""
    if not _IDENTIFIER_RE.match(table_name):
        raise ValueError(f"非法的表名标识符: {table_name!r}")
    return table_name


def generate_enable_rls_sql(table_name: str) -> list[str]:
    """生成启用与强制执行 PostgreSQL 多租户/用户 RLS 策略的 DDL 语句列表。"""
    tbl = _validate_table_name(table_name)
    # Fail-Closed：未设置 app.current_tenant_id / app.current_user_id 时返回 NULL，拒绝越权读写
    tenant_expr = "NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"
    user_expr = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
    role_expr = "COALESCE(current_setting('app.current_role', true), '')"

    if tbl in USER_AND_TENANT_RLS_TABLES:
        extra_roles = (
            "('operator', 'support', 'agent')"
            if tbl in ("payment_orders", "broker_rebate_records")
            else "('operator', 'support')"
        )
        policy_expr = (
            f"({role_expr} = 'super_admin') OR "
            f"(tenant_id = {tenant_expr} AND "
            f"(user_id = {user_expr} OR {role_expr} IN {extra_roles}))"
        )
    else:
        policy_expr = f"({role_expr} = 'super_admin') OR (tenant_id = {tenant_expr})"

    return [
        f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;",
        f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;",
        f"DROP POLICY IF EXISTS tenant_isolation_policy ON {tbl};",
        (
            f"CREATE POLICY tenant_isolation_policy ON {tbl} "
            f"USING ({policy_expr}) "
            f"WITH CHECK ({policy_expr});"
        ),
    ]


def generate_disable_rls_sql(table_name: str) -> list[str]:
    """生成回滚移除表 RLS 策略的 DDL 语句列表。"""
    tbl = _validate_table_name(table_name)
    return [
        f"DROP POLICY IF EXISTS tenant_isolation_policy ON {tbl};",
        f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;",
        f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;",
    ]
