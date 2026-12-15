"""新增 exchange_accounts 交易所 API Key 绑定账户表及 PostgreSQL RLS 策略。

Revision ID: 0003_exchange_accounts
Revises: 0002_user_tenant_rbac_rls
Create Date: 2026-12-14 00:15:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.rls import generate_disable_rls_sql, generate_enable_rls_sql

revision: str = "0003_exchange_accounts"
down_revision: str | Sequence[str] | None = "0002_user_tenant_rbac_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建 exchange_accounts 表并开启行级安全策略 (RLS)。"""
    op.create_table(
        "exchange_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("env", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=80), nullable=False),
        sa.Column("masked_api_key", sa.String(length=64), nullable=False),
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("dek_nonce_b64", sa.String(length=64), nullable=False),
        sa.Column("encrypted_dek_b64", sa.String(length=512), nullable=False),
        sa.Column("encrypted_key", sa.JSON(), nullable=False),
        sa.Column("encrypted_secret", sa.JSON(), nullable=False),
        sa.Column("encrypted_passphrase", sa.JSON(), nullable=True),
        sa.Column("key_fingerprint", sa.String(length=128), nullable=False),
        sa.Column("permissions", sa.JSON(), server_default="{}", nullable=False),
        sa.Column(
            "has_withdraw_permission",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), server_default="active", nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "has_withdraw_permission = false",
            name="ck_exchange_accounts_no_withdraw",
        ),
        sa.CheckConstraint(
            "env IN ('live', 'demo', 'testnet')",
            name="ck_exchange_accounts_valid_env",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "exchange",
            "env",
            "key_fingerprint",
            name="uq_exchange_accounts_fingerprint",
        ),
    )
    op.create_index(
        op.f("ix_exchange_accounts_tenant_id"),
        "exchange_accounts",
        ["tenant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_exchange_accounts_user_id"),
        "exchange_accounts",
        ["user_id"],
        unique=False,
    )

    for sql in generate_enable_rls_sql("exchange_accounts"):
        op.execute(sql)


def downgrade() -> None:
    """回滚删除 exchange_accounts 表与 RLS 策略。"""
    for sql in generate_disable_rls_sql("exchange_accounts"):
        op.execute(sql)
    op.drop_index(op.f("ix_exchange_accounts_user_id"), table_name="exchange_accounts")
    op.drop_index(op.f("ix_exchange_accounts_tenant_id"), table_name="exchange_accounts")
    op.drop_table("exchange_accounts")
