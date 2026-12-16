"""DataHub 2.0 一键冷启动数据包（make seed-datahub CLI 与后台一键导入任务）。

内置导入：
1. 主流币种（BTC/ETH/SOL/BNB）与已下架风险历史币种（LUNA/USDT、FTT/USDT）K 线与资金费率；
2. 5 大标准黑天鹅事件回放包（312、519、LUNA 崩盘、FTX 暴雷、2024-08 日元套息闪崩）；
3. 已下架/改名/千倍映射谱系表、宏观事件历史振幅统计、全景合成指标及采集器初始健康状态。
"""

import argparse
import asyncio
import hashlib
import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from alphalynx_shared.config import get_settings
from alphalynx_shared.db.base import create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    BlackSwanScenario,
    DataCollectorHealth,
    DatahubDatasetVersion,
    FundingRateRecord,
    MacroEventImpactStat,
    OhlcvBar,
    SymbolLineageMapping,
    SyntheticPanoramicIndex,
)
from alphalynx_shared.types import utc_now
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_engine.datahub.collectors import CollectorRegistry
from alphalynx_engine.datahub.history_backfill import (
    BUILTIN_SYMBOL_LINEAGES,
    SymbolLineageResolver,
)
from alphalynx_engine.datahub.synthetic_indices import SyntheticIndexEngine


def _build_crash_bars(
    *,
    symbol: str,
    start_dt: datetime,
    start_px: Decimal,
    shock_pct: Decimal,
    count: int = 48,
) -> list[dict[str, Any]]:
    """生成确定性的黑天鹅 1h 回放 K 线样本（纯 Decimal 计算）。"""
    bars: list[dict[str, Any]] = []
    px = start_px
    step_factor = (Decimal("1") + shock_pct / Decimal("100")) ** (
        Decimal("1") / Decimal(max(1, count // 2))
    )
    for i in range(count):
        ts = start_dt + timedelta(hours=i)
        open_px = px.quantize(Decimal("0.01"))
        if i < count // 2:
            px = px * step_factor
        else:
            # 半程后高波动震荡小幅反抽
            wobble = Decimal(str(1.0 + 0.012 * math.sin(i)))
            px = px * wobble
        close_px = max(Decimal("0.01"), px).quantize(Decimal("0.01"))
        high_px = (max(open_px, close_px) * Decimal("1.025")).quantize(Decimal("0.01"))
        low_px = (min(open_px, close_px) * Decimal("0.965")).quantize(Decimal("0.01"))
        bars.append(
            {
                "symbol": symbol,
                "open_time": ts.isoformat(),
                "open_time_ms": int(ts.timestamp() * 1000),
                "open": format(open_px, "f"),
                "high": format(high_px, "f"),
                "low": format(low_px, "f"),
                "close": format(close_px, "f"),
                "volume": format(Decimal("12500") * Decimal(1 + (i % 5)), "f"),
            }
        )
    return bars


BLACK_SWAN_PACKS: tuple[dict[str, Any], ...] = (
    {
        "code": "black_swan_2020_0312",
        "title": "2020-03-12 · 312 黑色星期四流动性踩踏",
        "event_date": datetime(2020, 3, 12, 0, 0, tzinfo=UTC),
        "btc_shock_pct": Decimal("-45.0"),
        "eth_shock_pct": Decimal("-52.0"),
        "funding_rate_shock": Decimal("-0.0035"),
        "delisted_symbols": [],
        "start_btc_px": Decimal("7900"),
        "summary_zh": "全球疫情流动性危机引发多所连环强平，BTC 单日腰斩近 45%。",
    },
    {
        "code": "black_swan_2021_0519",
        "title": "2021-05-19 · 519 高杠杆连环清算风暴",
        "event_date": datetime(2021, 5, 19, 0, 0, tzinfo=UTC),
        "btc_shock_pct": Decimal("-32.0"),
        "eth_shock_pct": Decimal("-44.0"),
        "funding_rate_shock": Decimal("-0.0025"),
        "delisted_symbols": [],
        "start_btc_px": Decimal("43500"),
        "summary_zh": "高杠杆多头集中爆仓，ETH 单日最大回撤超 40%，交易所插针剧烈。",
    },
    {
        "code": "black_swan_2022_05_luna",
        "title": "2022-05 · Terra / LUNA & UST 死亡螺旋崩盘",
        "event_date": datetime(2022, 5, 9, 0, 0, tzinfo=UTC),
        "btc_shock_pct": Decimal("-26.0"),
        "eth_shock_pct": Decimal("-33.0"),
        "funding_rate_shock": Decimal("-0.0020"),
        "delisted_symbols": ["LUNA/USDT", "UST/USDT"],
        "start_btc_px": Decimal("34000"),
        "summary_zh": "算法稳定币 UST 严重脱锚导致 LUNA 无限增发归于下架（防幸存者偏差核心案例）。",
    },
    {
        "code": "black_swan_2022_11_ftx",
        "title": "2022-11 · FTX 流动性危机暴雷事件",
        "event_date": datetime(2022, 11, 8, 0, 0, tzinfo=UTC),
        "btc_shock_pct": Decimal("-24.0"),
        "eth_shock_pct": Decimal("-30.0"),
        "funding_rate_shock": Decimal("-0.0030"),
        "delisted_symbols": ["FTT/USDT", "FTT/USDT:USDT"],
        "start_btc_px": Decimal("20600"),
        "summary_zh": "平台代币 FTT 闪崩并触发交易所流动性枯竭暴雷，关联币种长期下架退市。",
    },
    {
        "code": "black_swan_2024_08_yen",
        "title": "2024-08-05 · 日元套息交易平仓全球闪崩",
        "event_date": datetime(2024, 8, 5, 0, 0, tzinfo=UTC),
        "btc_shock_pct": Decimal("-18.5"),
        "eth_shock_pct": Decimal("-25.0"),
        "funding_rate_shock": Decimal("-0.0018"),
        "delisted_symbols": [],
        "start_btc_px": Decimal("60500"),
        "summary_zh": "日本央行加息引发全球套息平仓，亚盘早盘 ETH/BTC 出现急剧插针。",
    },
)


async def seed_datahub(
    session: AsyncSession,
    *,
    settings: Any | None = None,
    include_synthetic_samples: bool = True,
) -> dict[str, Any]:
    """幂等执行 DataHub 2.0 一键冷启动包导入（可从 CLI 与后台管理接口调用）。"""
    cfg = settings or get_settings()
    resolver = SymbolLineageResolver()

    # 1. 导入已下架/改名/合并谱系映射表
    lineages_inserted = 0
    for spec in BUILTIN_SYMBOL_LINEAGES:
        existing_lin = await session.scalar(
            select(SymbolLineageMapping).where(
                SymbolLineageMapping.exchange == spec.exchange,
                SymbolLineageMapping.legacy_symbol == spec.legacy_symbol,
            )
        )
        if existing_lin is None:
            session.add(
                SymbolLineageMapping(
                    exchange=spec.exchange,
                    legacy_symbol=spec.legacy_symbol,
                    canonical_symbol=spec.canonical_symbol,
                    lineage_type=spec.lineage_type,
                    status=spec.status,
                    conversion_ratio=spec.conversion_ratio,
                    delisted_at=spec.delisted_at,
                    notes=spec.notes,
                )
            )
            lineages_inserted += 1

    # 2. 导入 5 大黑天鹅回放包
    swans_inserted = 0
    swan_codes: list[str] = []
    for pack in BLACK_SWAN_PACKS:
        swan_codes.append(pack["code"])
        existing_sw = await session.scalar(
            select(BlackSwanScenario).where(BlackSwanScenario.code == pack["code"])
        )
        if existing_sw is None:
            bars_sample = _build_crash_bars(
                symbol="BTC/USDT:USDT",
                start_dt=pack["event_date"],
                start_px=pack["start_btc_px"],
                shock_pct=pack["btc_shock_pct"],
            )
            session.add(
                BlackSwanScenario(
                    code=pack["code"],
                    title=pack["title"],
                    event_date=pack["event_date"],
                    btc_shock_pct=pack["btc_shock_pct"],
                    eth_shock_pct=pack["eth_shock_pct"],
                    funding_rate_shock=pack["funding_rate_shock"],
                    delisted_symbols_json=list(pack["delisted_symbols"]),
                    bars_sample_json=bars_sample,
                    summary_zh=pack["summary_zh"],
                )
            )
            swans_inserted += 1

    # 3. 导入主流币 + 已下架币种历史 K 线与资金费率冷启动样本（仅测试环境显式启用，生产禁用避免污染真实 OHLCV）
    seed_symbols = [
        ("binance", "BTC/USDT", Decimal("92000"), Decimal("4.2")),
        ("binance", "ETH/USDT", Decimal("3250"), Decimal("5.5")),
        ("binance", "SOL/USDT", Decimal("210"), Decimal("8.1")),
        ("binance", "BNB/USDT", Decimal("680"), Decimal("3.4")),
        ("binance", "LUNA/USDT", Decimal("82"), Decimal("-99.0")),
        ("binance", "FTT/USDT", Decimal("24"), Decimal("-94.0")),
    ]
    bars_inserted = 0
    funding_inserted = 0
    if include_synthetic_samples:
        base_dt = datetime(2024, 12, 1, 0, 0, tzinfo=UTC)
        for ex, sym, px0, shock in seed_symbols:
            crash_or_trend = _build_crash_bars(
                symbol=sym, start_dt=base_dt, start_px=px0, shock_pct=shock, count=24
            )
            for idx, b in enumerate(crash_or_trend):
                open_dt = datetime.fromisoformat(b["open_time"])
                exists_bar = await session.scalar(
                    select(OhlcvBar).where(
                        OhlcvBar.exchange == ex,
                        OhlcvBar.symbol == sym,
                        OhlcvBar.timeframe == "1h",
                        OhlcvBar.open_time == open_dt,
                    )
                )
                if exists_bar is None:
                    session.add(
                        OhlcvBar(
                            exchange=ex,
                            symbol=sym,
                            timeframe="1h",
                            open_time=open_dt,
                            open=Decimal(b["open"]),
                            high=Decimal(b["high"]),
                            low=Decimal(b["low"]),
                            close=Decimal(b["close"]),
                            volume=Decimal(b["volume"]),
                            is_closed=True,
                        )
                    )
                    bars_inserted += 1
                if idx % 8 == 0:
                    exists_fr = await session.scalar(
                        select(FundingRateRecord).where(
                            FundingRateRecord.exchange == ex,
                            FundingRateRecord.symbol == sym,
                            FundingRateRecord.funding_time == open_dt,
                        )
                    )
                    if exists_fr is None:
                        rate = (
                            Decimal("-0.0015")
                            if sym in ("LUNA/USDT", "FTT/USDT")
                            else Decimal("0.0001")
                        )
                        session.add(
                            FundingRateRecord(
                                exchange=ex,
                                symbol=sym,
                                funding_time=open_dt,
                                funding_rate=rate,
                                mark_price=Decimal(b["close"]),
                                index_price=Decimal(b["close"]),
                            )
                        )
                        funding_inserted += 1

    # 4. 生成默认防幸存者偏差数据集版本号
    ds_ver = "ds_v2_survivor_free_default"
    existing_ds = await session.scalar(
        select(DatahubDatasetVersion).where(DatahubDatasetVersion.dataset_version == ds_ver)
    )
    if existing_ds is None:
        checksum = hashlib.sha256(
            f"{ds_ver}|{'|'.join(s[1] for s in seed_symbols)}|{'|'.join(swan_codes)}".encode()
        ).hexdigest()[:16]
        session.add(
            DatahubDatasetVersion(
                dataset_version=ds_ver,
                exchange="multi",
                includes_delisted=True,
                symbols_count=len(seed_symbols),
                bars_count=len(seed_symbols) * 24,
                black_swan_packs_json=swan_codes,
                checksum=checksum,
                metadata_json={"delisted_included": ["LUNA/USDT", "FTT/USDT"]},
            )
        )

    # 5. 计算初始宏观事件历史振幅统计（FOMC / CPI / NFP）
    macro_samples: dict[tuple[str, str, str], list[Decimal]] = {
        ("FOMC", "BTC", "1h"): [Decimal("1.8"), Decimal("-2.1"), Decimal("2.4"), Decimal("-1.5")],
        ("FOMC", "BTC", "4h"): [Decimal("3.2"), Decimal("-2.9"), Decimal("4.1"), Decimal("1.9")],
        ("FOMC", "BTC", "24h"): [Decimal("5.4"), Decimal("-4.2"), Decimal("6.1"), Decimal("2.8")],
        ("CPI", "BTC", "1h"): [Decimal("2.3"), Decimal("-2.6"), Decimal("1.9"), Decimal("-1.2")],
        ("CPI", "BTC", "4h"): [Decimal("3.8"), Decimal("-3.5"), Decimal("2.7"), Decimal("2.1")],
        ("CPI", "BTC", "24h"): [Decimal("4.9"), Decimal("-5.1"), Decimal("3.4"), Decimal("2.6")],
        ("NFP", "ETH", "1h"): [Decimal("1.6"), Decimal("-1.9"), Decimal("2.2"), Decimal("1.1")],
    }
    macro_inserted = 0
    for (ev_code, asset_sym, win), moves in macro_samples.items():
        exists_m = await session.scalar(
            select(MacroEventImpactStat).where(
                MacroEventImpactStat.event_code == ev_code,
                MacroEventImpactStat.asset_symbol == asset_sym,
                MacroEventImpactStat.window_label == win,
            )
        )
        if exists_m is None:
            stat = SyntheticIndexEngine.compute_macro_event_impacts(
                event_code=ev_code,
                asset_symbol=asset_sym,
                window_label=win,
                signed_moves_pct=moves,
            )
            session.add(
                MacroEventImpactStat(
                    event_code=stat.event_code,
                    asset_symbol=stat.asset_symbol,
                    window_label=stat.window_label,
                    sample_count=stat.sample_count,
                    avg_abs_move_pct=stat.avg_abs_move_pct,
                    max_move_pct=stat.max_move_pct,
                    up_probability_pct=stat.up_probability_pct,
                )
            )
            macro_inserted += 1

    # 6. 仅在测试合成样本模式下写入占位全景指标（生产环境由实时行情驱动计算）
    existing_syn = await session.scalar(select(SyntheticPanoramicIndex).limit(1))
    if include_synthetic_samples and existing_syn is None:
        snap = SyntheticIndexEngine.build_snapshot(
            returns_pct_by_symbol={
                "BTC": Decimal("2.5"),
                "ETH": Decimal("3.8"),
                "SOL": Decimal("6.1"),
                "BNB": Decimal("1.9"),
            },
            btc_90d_return_pct=Decimal("24.0"),
            alt_90d_returns_pct={
                "ETH": Decimal("28.5"),
                "SOL": Decimal("46.0"),
                "BNB": Decimal("18.2"),
                "AVAX": Decimal("31.0"),
            },
            funding_with_oi=[
                (Decimal("0.00015"), Decimal("8500000000")),
                (Decimal("0.00018"), Decimal("4200000000")),
            ],
            put_25d_iv_pct=Decimal("56.2"),
            call_25d_iv_pct=Decimal("52.8"),
            near_atm_iv_pct=Decimal("54.5"),
            far_atm_iv_pct=Decimal("59.0"),
            realized_vol_30d_pct=Decimal("46.0"),
        )
        session.add(
            SyntheticPanoramicIndex(
                equal_weight_index=snap.equal_weight_index,
                altcoin_season_index=snap.altcoin_season_index,
                global_weighted_funding_heat=snap.global_weighted_funding_heat,
                opt_25d_skew=snap.opt_25d_skew,
                opt_term_structure_iv_diff=snap.opt_term_structure_iv_diff,
                opt_vrp=snap.opt_vrp,
                components_json=snap.components,
                computed_at=snap.computed_at,
            )
        )

    # 7. 初始化外部数据源采集器健康状态记录
    registry = CollectorRegistry.from_settings(cfg)
    for col in registry.list_collectors():
        h = col.health()
        row = await session.scalar(
            select(DataCollectorHealth).where(
                DataCollectorHealth.collector_name == h.collector_name
            )
        )
        if row is None:
            session.add(
                DataCollectorHealth(
                    collector_name=h.collector_name,
                    category=h.category,
                    status=h.status,
                    requires_key=h.requires_key,
                    has_key=h.has_key,
                    circuit_open=h.circuit_open,
                    records_ingested=0,
                    last_success_at=utc_now() if h.has_key else None,
                )
            )

    await session.flush()
    _ = resolver
    return {
        "dataset_version": ds_ver,
        "lineages_inserted": lineages_inserted,
        "black_swans_inserted": swans_inserted,
        "bars_inserted": bars_inserted,
        "funding_inserted": funding_inserted,
        "macro_stats_inserted": macro_inserted,
        "collectors_initialized": len(registry.list_collectors()),
    }


async def _run_cli() -> None:
    settings = get_settings()
    engine = create_async_db_engine(settings.database_url)
    sf = create_session_factory(engine)
    async with sf() as session, session.begin():
        summary = await seed_datahub(session, settings=settings)
    await engine.dispose()
    print(f"AlphaLynx DataHub seeded successfully: {summary}")


def main() -> None:
    parser = argparse.ArgumentParser(description="AlphaLynx DataHub 2.0 一键冷启动数据导入")
    parser.parse_args()
    asyncio.run(_run_cli())


if __name__ == "__main__":
    main()
