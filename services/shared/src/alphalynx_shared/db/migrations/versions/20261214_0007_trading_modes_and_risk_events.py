"""新增平台级 trading_modes 配置表及扩展 risk_events 审计字段。

Revision ID: 0007_trading_modes_and_risk_events
Revises: 0006_core_bots_orders_logs
Create Date: 2026-12-14 01:30:00+00:00
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric
from alphalynx_shared.enums import TRADING_MODE_PRESETS, TradingMode

revision: str = "0007_trading_modes_and_risk_events"
down_revision: str | Sequence[str] | None = "0006_core_bots_orders_logs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建 trading_modes 表并预置 PROJECT_SPEC 全部交易模式；扩展 risk_events。"""
    trading_modes_table = op.create_table(
        "trading_modes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False),
        sa.Column("label_zh", sa.String(length=64), nullable=False),
        sa.Column("max_leverage", DecimalNumeric, nullable=False),
        sa.Column("risk_per_trade_pct", DecimalNumeric, nullable=False),
        sa.Column("daily_loss_limit_pct", DecimalNumeric, nullable=False),
        sa.Column("max_drawdown_limit_pct", DecimalNumeric, nullable=False),
        sa.Column(
            "allowed_strategies",
            sa.JSON(),
            server_default="[]",
            nullable=False,
        ),
        sa.Column(
            "circuit_breaker_action",
            sa.String(length=32),
            server_default="stop_new_orders",
            nullable=False,
        ),
        sa.Column(
            "is_circuit_breaker_enabled",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column(
            "enabled_by_default",
            sa.Boolean(),
            server_default=sa.true(),
            nullable=False,
        ),
        sa.Column("max_equity_usdt", DecimalNumeric, nullable=True),
        sa.Column(
            "requires_risk_disclosure",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "is_circuit_breaker_enabled = true",
            name="tm_circuit_breakers_always_enabled",
        ),
        sa.CheckConstraint(
            "CAST(max_leverage AS NUMERIC) >= 1 AND CAST(max_leverage AS NUMERIC) <= 20",
            name="tm_safe_max_leverage",
        ),
        sa.CheckConstraint(
            (
                "CAST(daily_loss_limit_pct AS NUMERIC) > 0 AND "
                "CAST(max_drawdown_limit_pct AS NUMERIC) > 0"
            ),
            name="tm_positive_circuit_breaker_thresholds",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mode"),
    )

    now = datetime.now(UTC)
    steady = TRADING_MODE_PRESETS[TradingMode.STEADY]
    seed_rows = [
        {
            "id": uuid.uuid4(),
            "mode": spec.mode.value,
            "label_zh": spec.label_zh,
            "max_leverage": spec.max_leverage,
            "risk_per_trade_pct": spec.risk_per_trade_pct,
            "daily_loss_limit_pct": spec.daily_loss_limit_pct,
            "max_drawdown_limit_pct": spec.max_drawdown_limit_pct,
            "circuit_breaker_action": "stop_new_orders",
            "is_circuit_breaker_enabled": True,
            "enabled_by_default": spec.enabled_by_default,
            "max_equity_usdt": spec.max_equity_usdt,
            "requires_risk_disclosure": spec.requires_risk_disclosure,
            "description": f"{spec.label_zh}模式（系统默认风控参数）",
            "created_at": now,
            "updated_at": now,
        }
        for spec in TRADING_MODE_PRESETS.values()
    ]
    for extra_mode, label in (
        (TradingMode.AI_MANAGED.value, "AI 托管"),
        (TradingMode.CUSTOM.value, "自定义"),
    ):
        seed_rows.append(
            {
                "id": uuid.uuid4(),
                "mode": extra_mode,
                "label_zh": label,
                "max_leverage": steady.max_leverage,
                "risk_per_trade_pct": steady.risk_per_trade_pct,
                "daily_loss_limit_pct": steady.daily_loss_limit_pct,
                "max_drawdown_limit_pct": steady.max_drawdown_limit_pct,
                "circuit_breaker_action": "stop_new_orders",
                "is_circuit_breaker_enabled": True,
                "enabled_by_default": True,
                "max_equity_usdt": None,
                "requires_risk_disclosure": False,
                "description": f"{label}模式（日亏损与总回撤熔断不可关闭）",
                "created_at": now,
                "updated_at": now,
            }
        )
    op.bulk_insert(trading_modes_table, seed_rows)

    op.add_column("risk_events", sa.Column("symbol", sa.String(length=64), nullable=True))
    op.add_column(
        "risk_events",
        sa.Column("action", sa.String(length=24), server_default="reject", nullable=False),
    )
    op.add_column("risk_events", sa.Column("original_quantity", DecimalNumeric, nullable=True))
    op.add_column("risk_events", sa.Column("adjusted_quantity", DecimalNumeric, nullable=True))
    op.add_column(
        "risk_events",
        sa.Column("notified", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    """回滚 risk_events 新增列与 trading_modes 表。"""
    op.drop_column("risk_events", "notified")
    op.drop_column("risk_events", "adjusted_quantity")
    op.drop_column("risk_events", "original_quantity")
    op.drop_column("risk_events", "action")
    op.drop_column("risk_events", "symbol")
    op.drop_table("trading_modes")
