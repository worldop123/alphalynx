"""API 集成测试：组合 VaR/CVaR、黑天鹅与自定义压测、1–100x 回放会话及挑战赛与 IDOR。"""

import base64
import os
import uuid
from typing import Any

import httpx
from alphalynx_api.auth import TenantUserContext, get_current_user
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.enums import RoleCode
from fastapi import Header


async def test_e6_risk_lab_var_stress_replay_and_idor(tmp_path: Any) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e6_risk_lab.db'}"
    master_b64 = base64.b64encode(os.urandom(32)).decode("ascii")
    settings = ApiSettings(
        env="development",
        database_url=db_url,
        kms_provider="env",
        kms_master_key_b64=master_b64,  # type: ignore[arg-type]
        jwt_secret_key="test_jwt_secret_key_at_least_32_bytes_ok",  # type: ignore[arg-type]
        centrifugo_token_hmac_secret="test_centrifugo_secret_at_least_32_bytes_ok",  # type: ignore[arg-type]
        key_fingerprint_pepper="test_fingerprint_pepper_at_least_32_bytes",  # type: ignore[arg-type]
    )
    app = create_app(settings=settings)
    t_id = uuid.uuid4()
    u1_id = uuid.uuid4()
    u2_id = uuid.uuid4()

    async def _fake_user(x_test_user: str = Header("u1")) -> TenantUserContext:
        return TenantUserContext(
            tenant_id=t_id,
            user_id=u1_id if x_test_user == "u1" else u2_id,
            roles=(RoleCode.USER.value,),
        )

    app.dependency_overrides[get_current_user] = _fake_user

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # 1. 组合 VaR/CVaR 与相关性
        r_var = await client.post(
            "/api/v1/risk-lab/portfolio-var",
            json={
                "total_equity_usdt": "10000",
                "positions": [
                    {
                        "account_id": "okx-1",
                        "exchange": "okx",
                        "symbol": "BTC/USDT:USDT",
                        "signed_quantity": "0.5",
                        "mark_price": "80000",
                        "leverage": "4",
                    }
                ],
                "historical_returns_by_symbol": {
                    "BTC/USDT:USDT": ["0.01", "-0.05", "-0.09", "0.02"]
                },
            },
        )
        assert r_var.status_code == 200
        var_data = r_var.json()["data"]
        assert var_data["deleverage_triggered"] is True
        assert var_data["max_symbol_concentration_pct"] == "100.00"

        # 2. 黑天鹅情景列表 & 自定义压力测试
        r_scen = await client.get("/api/v1/risk-lab/stress-test/scenarios")
        assert r_scen.status_code == 200 and len(r_scen.json()["data"]) == 5

        r_stress = await client.post(
            "/api/v1/risk-lab/stress-test/run",
            json={
                "total_equity_usdt": "20000",
                "positions": [
                    {
                        "account_id": "okx-1",
                        "strategy_key": "futures_grid",
                        "exchange": "okx",
                        "symbol": "BTC/USDT:USDT",
                        "signed_quantity": "0.5",
                        "mark_price": "80000",
                        "leverage": "4",
                        "liquidation_price": "60000",
                    }
                ],
                "custom_shock": {
                    "code": "btc_crash_35",
                    "title": "BTC 瞬跌 35%",
                    "btc_shock_pct": "-35",
                    "eth_shock_pct": "-40",
                    "funding_rate_shock": "-0.003",
                },
            },
        )
        assert r_stress.status_code == 200
        rep = r_stress.json()["data"]["reports"][0]
        assert rep["survived"] is False and rep["liquidated_positions_count"] == 1

        # 3. 回放模拟器：创建 25x 会话 -> 步进 -> 手动练盘下单 -> 提交 Lynx Hub 挑战赛 -> IDOR 校验
        r_rep = await client.post(
            "/api/v1/risk-lab/replay/sessions",
            json={"symbol": "BTC/USDT", "speed_multiplier": 25, "initial_capital_usdt": "10000"},
        )
        assert r_rep.status_code == 200
        sid = r_rep.json()["data"]["session_id"]

        r_step = await client.post(
            f"/api/v1/risk-lab/replay/sessions/{sid}/step",
            json={"bars_count": 5},
        )
        assert r_step.status_code == 200 and r_step.json()["data"]["cursor"] == 5

        r_ord = await client.post(
            f"/api/v1/risk-lab/replay/sessions/{sid}/manual-order",
            json={"side": "buy", "quantity": "0.002"},
        )
        assert r_ord.status_code == 200 and r_ord.json()["data"]["side"] == "buy"

        # 跨用户访问他人回放会话必报 404（IDOR 防护）
        r_idor = await client.post(
            f"/api/v1/risk-lab/replay/sessions/{sid}/step",
            headers={"X-Test-User": "u2"},
            json={"bars_count": 1},
        )
        assert r_idor.status_code == 404

        r_sub = await client.post(
            f"/api/v1/risk-lab/replay/sessions/{sid}/submit-challenge",
            json={"challenge_id": "hub_replay_2026", "display_name": "E6选手"},
        )
        assert r_sub.status_code == 200

        r_lb = await client.get("/api/v1/risk-lab/replay/challenges/hub_replay_2026/leaderboard")
        assert r_lb.status_code == 200 and len(r_lb.json()["data"]) == 1
