"""API 侧多专家 AI 决策、自然语言建策略、参数调优、复盘报告及后台管理接口测试。"""

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

from alphalynx_api.auth import TenantUserContext, get_current_user, get_rls_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    Bot,
    ExchangeCredential,
    Tenant,
    TradingModeProfile,
    User,
)
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


async def test_ai_applications_and_admin_endpoints(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'ai_api.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    cred_id, profile_id, bot_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    async with sf() as s, s.begin():
        s.add(Tenant(id=tenant_id, name="AI", slug="ai-t", plan_tier="pro"))
        s.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="ai@alphalynx.io",
                display_name="AI",
                password_hash="h",  # noqa: S106
                is_admin=True,
            )
        )
        s.add(
            ExchangeCredential(
                id=cred_id,
                tenant_id=tenant_id,
                user_id=user_id,
                exchange="okx",
                environment="demo",
                label="L",
                masked_api_key="okx_****1234",
                key_fingerprint="fp-ai-api",
                encrypted_envelope={"version": 1},
            )
        )
        s.add(
            TradingModeProfile(
                id=profile_id,
                tenant_id=tenant_id,
                user_id=user_id,
                name="AI 托管",
                mode="ai_managed",
                max_leverage=Decimal("3"),
                risk_per_trade_pct=Decimal("1.5"),
                daily_loss_limit_pct=Decimal("3"),
                max_drawdown_limit_pct=Decimal("12"),
                allowed_strategies=["trend_following"],
            )
        )
        s.add(
            Bot(
                id=bot_id,
                tenant_id=tenant_id,
                user_id=user_id,
                credential_id=cred_id,
                profile_id=profile_id,
                name="AITrendBot",
                exchange="okx",
                environment="demo",
                market_type="linear_perp",
                symbol="BTC/USDT:USDT",
                strategy_code="trend_following",
                trading_mode="ai_managed",
                strategy_params={"position_pct": "20", "stop_loss_pct": "5"},
                max_drawdown_pct=Decimal("14"),
                realized_pnl_usdt=Decimal("320"),
            )
        )

    app = create_app(settings=ApiSettings())

    async def _override_user() -> TenantUserContext:
        return TenantUserContext(
            tenant_id=tenant_id,
            user_id=user_id,
            roles=("super_admin", "user"),
        )

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with sf() as sess:
            yield sess
            await sess.commit()

    app.dependency_overrides[get_current_user] = _override_user
    app.dependency_overrides[get_rls_session] = _override_session

    try:
        with TestClient(app) as client:
            # 1. 多专家决策端点（无真实密钥时优雅降级记录 ai_decisions）
            dec = client.post(
                "/api/v1/ai/council/decide",
                json={
                    "symbol": "BTC/USDT:USDT",
                    "timeframe": "1h",
                    "last_price": "95000",
                    "trends_by_tf": {"1h": "up"},
                    "bot_id": str(bot_id),
                },
            )
            assert dec.status_code == 200
            dec_data = dec.json()["data"]
            assert dec_data["regime"] == "trend_up"
            assert dec_data["fallback_triggered"] is True

            # 2. 查询“AI 为什么这么做”决策历史
            hist = client.get("/api/v1/ai/decisions")
            assert hist.status_code == 200
            assert len(hist.json()["data"]) == 1

            # 3. 自然语言一句话生成策略草案
            nl = client.post(
                "/api/v1/ai/nl-strategy",
                json={"instruction": "稳健跑 ETH 永续合约趋势跟踪"},
            )
            assert nl.status_code == 200
            assert nl.json()["data"]["requires_user_confirmation"] is True
            assert nl.json()["data"]["strategy_code"] == "trend_following"

            # 4. AI 参数调优（ai_managed 模式自动生效）
            tune = client.post(f"/api/v1/ai/bots/{bot_id}/tune-params")
            assert tune.status_code == 200
            assert tune.json()["data"]["auto_applied"] is True

            # 5. AI 复盘官生成每周中文复盘报告
            rev = client.post(f"/api/v1/ai/bots/{bot_id}/review", json={"period": "weekly"})
            assert rev.status_code == 200
            assert "每周" in rev.json()["data"]["title_zh"]

            # 6. 管理员切换模型提供商 / 版本化 Prompt / 查询消耗费用
            prov = client.put(
                "/api/admin/v1/ai/provider",
                json={"provider": "qwen", "chat_model": "qwen-max"},
            )
            assert prov.status_code == 200
            assert prov.json()["data"]["provider"] == "qwen"

            pr = client.post(
                "/api/admin/v1/ai/prompts",
                json={
                    "agent_role": "technical_analyst",
                    "version": "v2",
                    "system_prompt": "v2 技术面分析提示词",
                },
            )
            assert pr.status_code == 200 and pr.json()["data"]["version"] == "v2"

            prompts_list = client.get("/api/admin/v1/ai/prompts")
            assert prompts_list.status_code == 200
            assert any(t["version"] == "v2" for t in prompts_list.json()["data"]["templates"])

            usage = client.get("/api/admin/v1/ai/usage")
            assert usage.status_code == 200
    finally:
        await engine.dispose()
