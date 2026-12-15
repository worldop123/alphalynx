"""DataHub 2.0 单元测试：可插拔采集器/降级/回填/防幸存者偏差/合成指标/冷归档/冷启动。"""

import io
import zipfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import anyio
from alphalynx_engine.backtest.engine import BacktestConfig, BacktestEngine
from alphalynx_engine.datahub import (
    BLACK_SWAN_PACKS,
    AssetMasterCollector,
    CoinglassCollector,
    CollectorRegistry,
    DataHubCleaner,
    DefiLlamaCollector,
    HistoricalBackfillService,
    MacroIndicatorCollector,
    OnchainFlowCollector,
    ParquetColdArchiver,
    SentimentNewsCollector,
    SymbolLineageResolver,
    SyntheticIndexEngine,
    compute_asset_risk_rating,
    seed_datahub,
)
from alphalynx_engine.exchange_adapters.models import NormalizedKline
from alphalynx_shared.db.base import Base, create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    BlackSwanScenario,
    DataQualityEvent,
    OhlcvBar,
    SymbolLineageMapping,
)
from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType
from alphalynx_shared.types import utc_now
from sqlalchemy import func, select


async def test_collectors_graceful_skip_fallback_and_health() -> None:
    # 未配付费 Key 的采集器（如 FRED / Coinglass）必须优雅跳过，不抛异常
    macro = MacroIndicatorCollector(fred_api_key="")
    cg_paid = CoinglassCollector(api_key="")
    res_macro = await macro.backfill()
    res_cg = await cg_paid.backfill()
    assert res_macro.status == "skipped_no_key"
    assert res_cg.status == "skipped_no_key"
    assert macro.health().status == "skipped_no_key"

    # CoinGecko 失败自动降级到 CoinPaprika
    async def _mock_cg_fail(url: str, _params: dict[str, Any] | None) -> Any:
        if "coingecko.com" in url:
            raise TimeoutError("coingecko timeout")
        return [{"symbol": "btc", "rank": 1, "quotes": {"USD": {"market_cap": 1800000000000}}}]

    asset_col = AssetMasterCollector(http_get=_mock_cg_fail)
    res_asset = await asset_col.backfill()
    assert res_asset.status == "ok"
    assert res_asset.metrics[0].source == "coinpaprika"
    assert res_asset.metrics[0].payload["risk_rating"] == "low"
    assert compute_asset_risk_rating(
        market_cap_usd=Decimal("10000000"), fdv_usd=None, listing_age_days=100
    ) == "high"

    # DefiLlama + Alternative.me + Onchain mempool.space 免费降级
    async def _mock_defi(url: str, _params: dict[str, Any] | None) -> Any:
        if "stablecoins" in url:
            return {"peggedAssets": [{"circulating": {"peggedUSD": "195000000000"}}]}
        return [{"name": "Ethereum", "tvl": "65000000000"}]

    defi_col = DefiLlamaCollector(http_get=_mock_defi)
    assert (await defi_col.backfill()).status == "ok"

    async def _mock_sent(url: str, _params: dict[str, Any] | None) -> Any:
        if "alternative.me" in url:
            return {"data": [{"value": "74", "value_classification": "Greed"}]}
        return "<rss><channel><item><title>BTC News</title></item></channel></rss>"

    sent_col = SentimentNewsCollector(http_get=_mock_sent)
    sent_res = await sent_col.backfill()
    assert sent_res.status == "ok"
    assert sent_res.metrics[0].value == Decimal("74")

    onchain_col = OnchainFlowCollector(
        http_get=lambda _u, _p: _async_val({"fastestFee": 28, "halfHourFee": 20})  # type: ignore[arg-type]
    )
    on_res = await onchain_col.backfill()
    assert on_res.status == "ok"
    assert on_res.metrics[0].source == "mempool_space"

    reg = CollectorRegistry([macro, cg_paid, asset_col, defi_col, sent_col, onchain_col])
    assert len(reg.health_report()) == 6


async def _async_val(val: Any) -> Any:
    return val


async def test_historical_backfill_lineage_cleaner_and_backtest_dataset_version() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "BTCUSDT-1m-2024-08.csv",
            "1722470400000,64000,64100,63900,64050,120.5\n"
            "1722470460000,64050,64200,64000,64150,95.2\n",
        )
    zip_bytes = buf.getvalue()

    async def _mock_http(url: str, _params: dict[str, Any] | None) -> Any:
        if "data.binance.vision" in url:
            return zip_bytes
        if "okx.com" in url:
            return {"data": [["1722470400000", "64000", "64100", "63900", "64050", "10"]]}
        if "bybit.com" in url:
            return {
                "result": {
                    "list": [["1722470400000", "64000", "64100", "63900", "64050", "12"]]
                }
            }
        return {"result": {"data": [[1722470400000, 55.2, 56.0, 54.8, 55.6]]}}

    svc = HistoricalBackfillService(http_get=_mock_http)
    b_bars = await svc.fetch_binance_vision_klines(symbol="BTC/USDT")
    o_bars = await svc.fetch_okx_history_candles(inst_id="BTC-USDT-SWAP", symbol="BTC/USDT:USDT")
    by_bars = await svc.fetch_bybit_history_klines(symbol_code="BTCUSDT", symbol="BTC/USDT:USDT")
    dvol = await svc.fetch_deribit_dvol_history(start_ms=1722470400000, end_ms=1722474000000)
    assert len(b_bars) == 2
    assert len(o_bars) == 1
    assert len(by_bars) == 1
    assert dvol[0]["close"] == Decimal("55.6")

    # 改名/已下架谱系与防幸存者偏差版本
    resolver = SymbolLineageResolver()
    canon, ratio = resolver.resolve_canonical("binance", "MATIC/USDT")
    assert canon == "POL/USDT" and ratio == Decimal("1")
    delisted = resolver.list_delisted_symbols("binance")
    assert any(s.legacy_symbol == "LUNA/USDT" for s in delisted)
    ver = resolver.build_dataset_version(exchange="binance", symbols=["BTC/USDT"])
    assert "_sf_" in ver

    # 缺口检测与单根极端插针清洗
    t0 = 1722470400000
    noisy = [
        NormalizedKline(
            ExchangeId.BINANCE,
            AccountEnvironment.LIVE,
            MarketType.SPOT,
            "BTC/USDT",
            "1m",
            t0,
            Decimal("100"),
            Decimal("102"),
            Decimal("99"),
            Decimal("101"),
            Decimal("10"),
            True,
        ),
        # 故意跳空 1 分钟，并在第 2 根制造 250 异常向上插针但收盘回到 101
        NormalizedKline(
            ExchangeId.BINANCE,
            AccountEnvironment.LIVE,
            MarketType.SPOT,
            "BTC/USDT",
            "1m",
            t0 + 120_000,
            Decimal("101"),
            Decimal("250"),
            Decimal("100"),
            Decimal("101"),
            Decimal("15"),
            True,
        ),
        NormalizedKline(
            ExchangeId.BINANCE,
            AccountEnvironment.LIVE,
            MarketType.SPOT,
            "BTC/USDT",
            "1m",
            t0 + 180_000,
            Decimal("101"),
            Decimal("103"),
            Decimal("100"),
            Decimal("102"),
            Decimal("12"),
            True,
        ),
    ]
    cleaned = DataHubCleaner.inspect_and_clean(noisy, timeframe="1m")
    assert cleaned.gaps_detected == 1
    assert cleaned.spikes_detected == 1
    assert cleaned.cleaned_bars[1].high < Decimal("250")

    # 回测引擎默认启用含已下架币种的数据集版本
    engine = BacktestEngine()
    bt_bars = [
        NormalizedKline(
            ExchangeId.OKX,
            AccountEnvironment.SHADOW,
            MarketType.LINEAR_PERP,
            "BTC/USDT:USDT",
            "1h",
            t0 + i * 3_600_000,
            Decimal(str(50000 + i * 100)),
            Decimal(str(50200 + i * 100)),
            Decimal(str(49900 + i * 100)),
            Decimal(str(50100 + i * 100)),
            Decimal("100"),
            True,
        )
        for i in range(40)
    ]
    bt_res = await engine.run(
        BacktestConfig(strategy_code="ema_trend", symbol="BTC/USDT:USDT"),
        bars=bt_bars,
    )
    assert bt_res.includes_delisted is True
    assert bt_res.dataset_version.startswith("ds_v2_sf_")


def test_synthetic_panoramic_indices_and_macro_impacts() -> None:
    snap = SyntheticIndexEngine.build_snapshot(
        returns_pct_by_symbol={"BTC": Decimal("2"), "ETH": Decimal("6")},
        btc_90d_return_pct=Decimal("20"),
        alt_90d_returns_pct={
            "ETH": Decimal("35"),
            "SOL": Decimal("50"),
            "BNB": Decimal("15"),
            "AVAX": Decimal("25"),
        },
        funding_with_oi=[
            (Decimal("0.0001"), Decimal("1000")),
            (Decimal("0.0002"), Decimal("3000")),
        ],
        put_25d_iv_pct=Decimal("58"),
        call_25d_iv_pct=Decimal("52"),
        near_atm_iv_pct=Decimal("55"),
        far_atm_iv_pct=Decimal("60"),
        realized_vol_30d_pct=Decimal("48"),
    )
    assert snap.equal_weight_index == Decimal("104.0000")
    assert snap.altcoin_season_index == Decimal("75.00")
    assert snap.opt_25d_skew == Decimal("6.0000")
    assert snap.opt_term_structure_iv_diff == Decimal("5.0000")
    assert snap.opt_vrp == Decimal("7.0000")

    macro = SyntheticIndexEngine.compute_macro_event_impacts(
        event_code="FOMC",
        asset_symbol="BTC",
        window_label="4h",
        signed_moves_pct=[Decimal("2.0"), Decimal("-4.0"), Decimal("3.0"), Decimal("1.0")],
    )
    assert macro.sample_count == 4
    assert macro.avg_abs_move_pct == Decimal("2.5000")
    assert macro.max_move_pct == Decimal("4.0000")
    assert macro.up_probability_pct == Decimal("75.00")


async def test_seed_datahub_idempotent_and_cold_parquet_archiver(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'e1_datahub.db'}"
    engine = create_async_db_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sf = create_session_factory(engine)

    # 幂等冷启动包导入
    async with sf() as s, s.begin():
        first = await seed_datahub(s)
    async with sf() as s, s.begin():
        second = await seed_datahub(s)

    assert first["black_swans_inserted"] == len(BLACK_SWAN_PACKS) == 5
    assert first["bars_inserted"] > 0
    assert second["black_swans_inserted"] == 0
    assert second["bars_inserted"] == 0

    # 插入一条 45 天前的冷 OHLCV 记录测试 Parquet 冷归档
    old_dt = utc_now() - timedelta(days=45)
    async with sf() as s, s.begin():
        s.add(
            OhlcvBar(
                exchange="binance",
                symbol="BTC/USDT",
                timeframe="1h",
                open_time=old_dt,
                open=Decimal("70000"),
                high=Decimal("70500"),
                low=Decimal("69500"),
                close=Decimal("70200"),
                volume=Decimal("500"),
                is_closed=True,
            )
        )

    archiver = ParquetColdArchiver(local_dir=tmp_path / "parquet_cold")
    async with sf() as s, s.begin():
        arch_res = await archiver.archive_older_than_days(s, cutoff_days=30)
    assert arch_res.archived_rows >= 1
    assert arch_res.file_path is not None
    assert await anyio.Path(arch_res.file_path).exists()
    assert arch_res.sha256_checksum is not None

    async with sf() as s:
        swan_cnt = await s.scalar(select(func.count(BlackSwanScenario.id)))
        lin_cnt = await s.scalar(select(func.count(SymbolLineageMapping.id)))
        dq_cnt = await s.scalar(select(func.count(DataQualityEvent.id)))
        assert swan_cnt == 5
        assert lin_cnt is not None and lin_cnt >= 6
        assert dq_cnt == 1

    await engine.dispose()
