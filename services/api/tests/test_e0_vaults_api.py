"""API 集成测试：8 大赚U方案、Vaults 隔离、只进不出保险箱、冷静期拦截与 IDOR 隔离。"""

import uuid
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_api.auth import TenantUserContext, get_current_user
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import ExchangeCredential, Tenant, TradingModeProfile, User
from alphalynx_shared.enums import RoleCode, TradingMode
from fastapi import Header


async def test_e0_vaults_schemes_lockbox_cooldown_barbell_and_idor(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e0_vaults.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)
    settings = ApiSettings(env="development", database_url=db_url)

    t_id = uuid.uuid4()
    u1_id = uuid.uuid4()
    u2_id = uuid.uuid4()
    cred1_id = uuid.uuid4()
    prof1_id = uuid.uuid4()

    async with sf() as s, s.begin():
        s.add(Tenant(id=t_id, name="E0Tenant", slug="e0tenant", plan_tier="team"))
        s.add(
            User(
                id=u1_id,
                tenant_id=t_id,
                email="u1@alphalynx.io",
                display_name="U1",
                password_hash="h1",  # noqa: S106
            )
        )
        s.add(
            User(
                id=u2_id,
                tenant_id=t_id,
                email="u2@alphalynx.io",
                display_name="U2",
                password_hash="h2",  # noqa: S106
            )
        )
        s.add(
            ExchangeCredential(
                id=cred1_id,
                tenant_id=t_id,
                user_id=u1_id,
                exchange="okx",
                environment="demo",
                label="okx-demo",
                masked_api_key="okx***demo",
                key_fingerprint="fp-e0-1",
                encrypted_envelope={"ciphertext": "enc"},
            )
        )
        s.add(
            TradingModeProfile(
                id=prof1_id,
                tenant_id=t_id,
                user_id=u1_id,
                name="Steady",
                mode=TradingMode.STEADY.value,
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=[],
                is_circuit_breaker_enabled=True,
                is_default=True,
            )
        )

    app = create_app(settings=settings)
    app.state.db_engine = engine
    app.state.public_session_factory = sf

    def _ctx(x_test_user: str = Header(default="u1")) -> TenantUserContext:
        uid = u2_id if x_test_user == "u2" else u1_id
        return TenantUserContext(
            tenant_id=t_id,
            user_id=uid,
            roles=(RoleCode.USER.value,),
            permissions=("self:profile:read",),
        )

    app.dependency_overrides[get_current_user] = _ctx

    async def _test_rls_session() -> Any:
        async with sf() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    from alphalynx_api.auth import get_rls_session

    app.dependency_overrides[get_rls_session] = _test_rls_session

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1. 查询 8 大方案（含 10 条规范条目，无违规承诺词汇）
        schemes_res = await client.get("/api/v1/vaults/schemes")
        assert schemes_res.status_code == 200
        schemes = schemes_res.json()["data"]
        assert len(schemes) == 10
        raw_txt = schemes_res.text
        for banned in ("稳赚", "保本", "零风险", "必赚"):
            assert banned not in raw_txt

        # 2. 资金规模适配器：30U 现货/微资网格自动压缩格数
        size_res = await client.post(
            "/api/v1/vaults/size-check",
            json={
                "available_capital_usdt": "30",
                "scheme_code": "l4_rocket_profit_snowball",
                "min_notional_usdt": "5",
                "requested_grid_count": 30,
            },
        )
        assert size_res.status_code == 200
        assert size_res.json()["data"]["compatible"] is True
        assert size_res.json()["data"]["recommended_grid_count"] == 6

        # 3. L4 火箭仓未签风险确认或 >200U 必须拒绝
        r_no_ack = await client.post(
            "/api/v1/vaults",
            json={
                "name": "Rocket-Bad",
                "scheme_code": "l4_rocket_profit_snowball",
                "initial_principal_usdt": "100",
                "risk_acknowledged": False,
            },
        )
        assert r_no_ack.status_code == 422

        r_over = await client.post(
            "/api/v1/vaults",
            json={
                "name": "Rocket-Over",
                "scheme_code": "l4_rocket_profit_snowball",
                "initial_principal_usdt": "250",
                "risk_acknowledged": True,
            },
        )
        assert r_over.status_code == 422

        # 4. 正常创建金库 + 火箭仓
        r_treasury = await client.post(
            "/api/v1/vaults",
            json={
                "name": "S1-Treasury",
                "scheme_code": "s1_barbell_dual",
                "initial_principal_usdt": "900",
                "lockbox_pct": "25",
                "sweep_multiplier": "2.0",
                "barbell_rocket_ratio_pct": "10",
            },
        )
        assert r_treasury.status_code == 201
        treasury_id = r_treasury.json()["data"]["id"]

        r_rocket = await client.post(
            "/api/v1/vaults",
            json={
                "name": "L4-Rocket",
                "scheme_code": "l4_rocket_profit_snowball",
                "initial_principal_usdt": "100",
                "lockbox_pct": "20",
                "sweep_multiplier": "2.0",
                "risk_acknowledged": True,
            },
        )
        assert r_rocket.status_code == 201
        rocket_id = r_rocket.json()["data"]["id"]

        # 5. 结算盈利 +50U -> 锁入 10U 到只进不出保险箱，幂等重放不重复锁入
        s1 = await client.post(
            f"/api/v1/vaults/{rocket_id}/settle-profit",
            json={"realized_pnl_usdt": "50", "idempotency_key": "settle-1"},
        )
        assert s1.status_code == 200
        assert Decimal(s1.json()["data"]["locked_to_lockbox_usdt"]) == Decimal("10")

        s1_dup = await client.post(
            f"/api/v1/vaults/{rocket_id}/settle-profit",
            json={"realized_pnl_usdt": "50", "idempotency_key": "settle-1"},
        )
        assert s1_dup.status_code == 200
        assert s1_dup.json()["data"]["idempotent_hit"] is True

        # 6. 禁止从利润保险箱转出
        wd = await client.post(
            f"/api/v1/vaults/{rocket_id}/lockbox-withdraw",
            json={"amount_usdt": "5"},
        )
        assert wd.status_code == 422

        # 7. S1 杠铃再平衡：火箭权益 150U(含10U保险箱) + 金库 900U -> 抽回 45U 到金库
        rb = await client.post(
            f"/api/v1/vaults/{treasury_id}/barbell-rebalance",
            json={"rocket_vault_id": rocket_id, "idempotency_key": "rebal-1"},
        )
        assert rb.status_code == 200
        assert rb.json()["data"]["plan"]["direction"] == "rocket_to_vault"
        assert Decimal(rb.json()["data"]["plan"]["transfer_usdt"]) == Decimal("45")

        # 8. 触发亏损超限进入冷静期：禁止补仓与新建火箭仓，也禁止往该仓绑定新机器人
        loss = await client.post(
            f"/api/v1/vaults/{rocket_id}/settle-profit",
            json={"realized_pnl_usdt": "-90", "idempotency_key": "settle-loss-1"},
        )
        assert loss.status_code == 200
        assert loss.json()["data"]["vault"]["status"] == "cooling_down"

        bad_topup = await client.post(
            f"/api/v1/vaults/{rocket_id}/topup",
            json={
                "amount_usdt": "20",
                "total_user_equity_usdt": "1000",
                "idempotency_key": "topup-1",
            },
        )
        assert bad_topup.status_code == 422

        bad_new_l4 = await client.post(
            "/api/v1/vaults",
            json={
                "name": "L4-Blocked-By-Cooldown",
                "scheme_code": "l4_rocket_radar_sniper",
                "initial_principal_usdt": "50",
                "risk_acknowledged": True,
            },
        )
        assert bad_new_l4.status_code == 422

        # 9. 向后兼容：传统不传 vault_id 的建机器人照常成功
        legacy_bot = await client.post(
            "/api/v1/bots",
            json={
                "name": "Legacy-Bot",
                "credential_id": str(cred1_id),
                "profile_id": str(prof1_id),
                "exchange": "okx",
                "environment": "demo",
                "market_type": "linear_perp",
                "symbol": "BTC/USDT:USDT",
                "strategy_code": "ema_trend",
                "allocated_equity_usdt": "100",
            },
        )
        assert legacy_bot.status_code == 201
        assert legacy_bot.json()["data"]["vault_id"] is None

        # 10. 跨用户 IDOR 隔离：用户 2 访问用户 1 资金仓返回 404
        idor = await client.get(
            f"/api/v1/vaults/{treasury_id}",
            headers={"X-Test-User": "u2"},
        )
        assert idor.status_code == 404

    await engine.dispose()
