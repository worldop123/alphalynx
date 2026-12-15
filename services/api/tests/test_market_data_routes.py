"""services/api/tests/test_market_data_routes.py — 公共行情 REST 与 WebSocket 接口测试。"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from alphalynx_api.auth import get_public_db_session
from alphalynx_api.deps import ApiSettings
from alphalynx_api.main import create_app
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import Asset, FundingRateRecord, Market, OhlcvBar
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


class _FakeKvStore:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)


async def test_market_data_rest_and_websocket(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'api_market.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)

    asset_id = uuid.uuid4()
    base_dt = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    async with session_factory() as session, session.begin():
        session.add(
            Asset(
                id=asset_id,
                canonical_symbol="PEPE",
                name="Pepe",
                coingecko_id="pepe",
                market_cap_usd=Decimal("4500000000"),
                market_cap_rank=22,
                sectors_json=["Meme"],
                symbol_aliases_json=["PEPE", "1000PEPE"],
                multiplier_map_json={"PEPE": "1", "1000PEPE": "1000"},
                last_synced_at=base_dt,
            )
        )
        session.add(
            Market(
                asset_id=asset_id,
                exchange="binance",
                symbol="1000PEPE/USDT:USDT",
                exchange_symbol="1000PEPEUSDT",
                base="1000PEPE",
                canonical_base="PEPE",
                base_multiplier=Decimal("1000"),
                quote="USDT",
                settle="USDT",
                market_type="linear_perp",
                status="active",
                active=True,
                tick_size=Decimal("0.0001"),
                step_size=Decimal("1"),
                min_amount=Decimal("1"),
                min_notional=Decimal("5"),
                contract_size=Decimal("1"),
                max_leverage=Decimal("50"),
            )
        )
        for i in range(30):
            session.add(
                OhlcvBar(
                    exchange="binance",
                    symbol="1000PEPE/USDT:USDT",
                    timeframe="1m",
                    open_time=base_dt + timedelta(minutes=i),
                    open=Decimal("0.0100") + Decimal(i) * Decimal("0.0001"),
                    high=Decimal("0.0105") + Decimal(i) * Decimal("0.0001"),
                    low=Decimal("0.0098") + Decimal(i) * Decimal("0.0001"),
                    close=Decimal("0.0102") + Decimal(i) * Decimal("0.0001"),
                    volume=Decimal("10000"),
                    is_closed=True,
                )
            )
        session.add(
            FundingRateRecord(
                exchange="binance",
                symbol="1000PEPE/USDT:USDT",
                funding_time=base_dt,
                funding_rate=Decimal("0.0001"),
                mark_price=Decimal("0.012"),
                index_price=Decimal("0.012"),
            )
        )

    settings = ApiSettings(env="development", database_url=db_url)
    app = create_app(settings=settings)
    kv = _FakeKvStore()
    kv.data["market:latest:ticker:binance:1000PEPE-USDT-USDT"] = json.dumps(
        {"exchange": "binance", "symbol": "1000PEPE/USDT:USDT", "last": "0.0123"}
    )
    app.state.market_kv_store = kv
    ws_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    app.state.market_ws_queue = ws_queue

    async def _override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session, session.begin():
            yield session

    app.dependency_overrides[get_public_db_session] = _override_session

    client = TestClient(app)
    try:
        mk_res = client.get(
            "/api/v1/market-data/markets",
            params={"exchange": "binance", "canonical_symbol": "PEPE"},
        )
        assert mk_res.status_code == 200
        assert len(mk_res.json()["data"]) == 1
        assert mk_res.json()["data"][0]["base_multiplier"] == "1000"

        asset_res = client.get("/api/v1/market-data/assets", params={"sector": "Meme"})
        assert asset_res.status_code == 200
        assert asset_res.json()["data"][0]["canonical_symbol"] == "PEPE"

        kline_res = client.get(
            "/api/v1/market-data/klines",
            params={"exchange": "binance", "symbol": "1000PEPE/USDT:USDT", "timeframe": "1m"},
        )
        assert kline_res.status_code == 200
        assert len(kline_res.json()["data"]) == 30

        tick_res = client.get(
            "/api/v1/market-data/ticker",
            params={"exchange": "binance", "symbol": "1000PEPE/USDT:USDT"},
        )
        assert tick_res.status_code == 200
        assert tick_res.json()["data"]["last"] == "0.0123"

        fr_res = client.get(
            "/api/v1/market-data/funding-rate",
            params={"exchange": "binance", "symbol": "1000PEPE/USDT:USDT"},
        )
        assert fr_res.status_code == 200
        assert fr_res.json()["data"][0]["funding_rate"] == "0.0001"

        ind_res = client.get(
            "/api/v1/market-data/indicators",
            params={"exchange": "binance", "symbol": "1000PEPE/USDT:USDT", "timeframe": "1m"},
        )
        assert ind_res.status_code == 200
        assert ind_res.json()["data"]["bars_count"] == 30
        assert ind_res.json()["data"]["indicators"]["rsi"] is not None

        with client.websocket_connect("/api/v1/market-data/ws") as ws:
            ws.send_json({"action": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"

            ws.send_json(
                {
                    "action": "subscribe",
                    "channels": ["ticker:binance:1000PEPE/USDT:USDT"],
                }
            )
            snap = ws.receive_json()
            assert snap["type"] == "snapshot"
            assert snap["data"]["last"] == "0.0123"

            ws_queue.put_nowait(
                {
                    "channel": "ticker:binance:1000PEPE/USDT:USDT",
                    "data": {"last": "0.0125"},
                }
            )
            upd = ws.receive_json()
            assert upd["type"] == "update"
            assert upd["data"]["last"] == "0.0125"
    finally:
        await engine.dispose()
