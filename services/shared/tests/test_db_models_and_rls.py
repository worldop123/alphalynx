"""tests/test_db_models_and_rls.py — 多租户 ORM 模型、Decimal 映射与 RLS DDL 测试。"""

import uuid
from decimal import Decimal

import pytest
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    ExchangeCredential,
    StrategyOrder,
    Tenant,
    TradingModeProfile,
    User,
)
from alphalynx_shared.db.rls import (
    TENANT_SCOPED_TABLES,
    generate_disable_rls_sql,
    generate_enable_rls_sql,
)
from sqlalchemy.exc import IntegrityError


def test_rls_ddl_covers_all_tenant_scoped_tables() -> None:
    expected = {
        "users",
        "user_profiles",
        "user_roles",
        "devices",
        "login_logs",
        "audit_logs",
        "invitations",
        "refresh_tokens",
        "exchange_credentials",
        "bots",
    }
    assert expected.issubset(set(TENANT_SCOPED_TABLES))

    for table in TENANT_SCOPED_TABLES:
        enable_sql = "\n".join(generate_enable_rls_sql(table))
        assert f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;" in enable_sql
        assert f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;" in enable_sql
        assert "app.current_tenant_id" in enable_sql
        if table in {"user_profiles", "devices", "exchange_credentials", "bots"}:
            assert "app.current_user_id" in enable_sql

        disable_sql = "\n".join(generate_disable_rls_sql(table))
        assert f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;" in disable_sql


async def test_models_decimal_roundtrip_and_security_constraints() -> None:
    engine = create_async_db_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = create_session_factory(engine)
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    cred_id = uuid.uuid4()

    async with session_factory() as session:
        session.add(Tenant(id=tenant_id, name="Alpha Team", slug="alpha-team"))
        session.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="trader@alphalynx.io",
                display_name="Trader",
                password_hash="argon2id$hashed",
            )
        )
        session.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="OKX Demo",
                masked_api_key="okx1****9999",
                key_fingerprint="fp_123456",
                encrypted_envelope={"version": 1, "key_id": "v1"},
                permissions={"read": True, "trade": True, "withdraw": False},
                has_withdraw_permission=False,
            )
        )
        session.add(
            TradingModeProfile(
                tenant_id=tenant_id,
                user_id=user_id,
                name="稳健默认",
                mode="steady",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["trend_ema", "grid_neutral"],
                is_circuit_breaker_enabled=True,
            )
        )
        session.add(
            StrategyOrder(
                tenant_id=tenant_id,
                user_id=user_id,
                credential_id=cred_id,
                client_order_id="cl-ord-001",
                exchange="okx",
                environment="demo",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                side="buy",
                order_type="limit",
                status="pending_risk",
                quantity=Decimal("0.123456789012345678"),
                price=Decimal("98765.4321"),
            )
        )
        await session.commit()

    # 验证 Decimal 精度无损恢复
    async with session_factory() as session:
        loaded_order = (
            await session.execute(
                StrategyOrder.__table__.select().where(
                    StrategyOrder.client_order_id == "cl-ord-001"
                )
            )
        ).one()
        assert loaded_order.quantity == Decimal("0.123456789012345678")
        assert loaded_order.price == Decimal("98765.432100000000000000")

    # 验证数据库约束禁止绑定带提现权限的 API Key
    async with session_factory() as session:
        session.add(
            ExchangeCredential(
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="binance",
                environment="live",
                label="Bad Key",
                masked_api_key="bad1****9999",
                key_fingerprint="fp_bad",
                encrypted_envelope={"version": 1},
                has_withdraw_permission=True,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()

    # 验证数据库约束禁止关闭熔断开关
    async with session_factory() as session:
        session.add(
            TradingModeProfile(
                tenant_id=tenant_id,
                user_id=user_id,
                name="Unsafe Mode",
                mode="custom",
                max_leverage=Decimal("5"),
                risk_per_trade_pct=Decimal("2"),
                daily_loss_limit_pct=Decimal("5"),
                max_drawdown_limit_pct=Decimal("15"),
                is_circuit_breaker_enabled=False,
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()

    await engine.dispose()
