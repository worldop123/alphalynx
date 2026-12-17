"""AlphaLynx 交易引擎微服务统一入口（worker / market-data / streams / pnl / radar / publisher）。"""

import argparse
import asyncio
import contextlib
import os
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from alphalynx_shared.config import Settings
from alphalynx_shared.crypto.envelope import EnvelopeCipher
from alphalynx_shared.crypto.kms import build_master_key_provider
from alphalynx_shared.db.base import create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import Bot, BotFill, ExchangeAccount
from alphalynx_shared.logging import configure_logging, get_logger
from alphalynx_shared.middleware import TraceIdMiddleware
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import utc_now
from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from redis.asyncio import Redis
from sqlalchemy import select

from alphalynx_engine.core.runner import BotWorkerManager
from alphalynx_engine.core.timeframe import resolve_configured_timeframe
from alphalynx_engine.exchanges.credentials import EngineAccountDecryptor
from alphalynx_engine.market_data.storage import MarketDataStore
from alphalynx_engine.market_data.ws_collector import CcxtProMarketCollector
from alphalynx_engine.observability import (
    BOTS_STATUS_GAUGE,
    QUEUE_BACKLOG_SIZE,
    RADAR_LAST_UPDATE_TS,
)
from alphalynx_engine.pnl.realtime_pnl import RealtimePnlService
from alphalynx_engine.realtime.bus import DEFAULT_STREAM_KEY, RedisEventBus
from alphalynx_engine.realtime.centrifugo import (
    CentrifugoPublisher,
    CoalescingRealtimeBridge,
)
from alphalynx_engine.realtime.events import ChannelSequenceTracker
from alphalynx_engine.realtime.normalizer import (
    AccountStateSnapshotStore,
    EventNormalizer,
)
from alphalynx_engine.risk.shield import LynxShield
from alphalynx_engine.streams.pool_manager import PrivateStreamPoolManager

logger = get_logger(__name__)

VALID_ROLES = (
    "engine-worker",
    "market-data",
    "streams",
    "pnl",
    "radar",
    "publisher",
)


def create_role_app(role: str, settings: Settings | None = None) -> FastAPI:
    """构建并托管指定引擎微服务角色的真实后台循环及 /healthz /readyz /metrics 探针。"""
    if role not in VALID_ROLES:
        raise ValueError(f"不支持的引擎服务角色: {role}，可选: {', '.join(VALID_ROLES)}")

    cfg = settings or Settings(service_name=f"alphalynx-{role}")
    configure_logging(service_name=cfg.service_name, log_level=cfg.log_level)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # type: ignore[no-untyped-def]
        stop_event = asyncio.Event()
        shard_id = os.getenv("ALPHALYNX_SHARD_ID", "0")
        worker_id = f"{role}-{shard_id}"
        redis_client: Redis | None = None
        default_admin_url = (
            "postgresql+asyncpg://alphalynx_admin:change_me_admin_password@localhost:5432/alphalynx"
        )
        effective_db_url = (
            cfg.database_admin_url
            if (
                settings is None
                and cfg.database_admin_url
                and cfg.database_admin_url != default_admin_url
                and "sqlite" not in cfg.database_url
            )
            else cfg.database_url
        )
        db_engine = create_async_db_engine(
            effective_db_url,
            pool_size=cfg.db_pool_size,
            max_overflow=cfg.db_max_overflow,
        )
        session_factory = create_session_factory(db_engine)
        close_callbacks: list[Callable[[], Awaitable[None]]] = []

        try:
            redis_client = Redis.from_url(
                cfg.redis_url, socket_connect_timeout=2.0, socket_timeout=2.0
            )
            await redis_client.ping()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "engine_role_redis_unavailable",
                role=role,
                error_type=type(exc).__name__,
            )
            if redis_client is not None:
                with contextlib.suppress(Exception):
                    await redis_client.aclose()
            redis_client = None

        async def _run_role_loop() -> None:
            if redis_client is None:
                while not stop_event.is_set():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                return

            bus = RedisEventBus(redis_client, maxlen=cfg.redis_stream_maxlen)
            seq_tracker = ChannelSequenceTracker(redis_client=redis_client)
            snapshots = AccountStateSnapshotStore(redis_client)
            normalizer = EventNormalizer(
                bus=bus,
                seq_tracker=seq_tracker,
                snapshot_store=snapshots,
            )

            if role == "publisher":
                publisher = CentrifugoPublisher(
                    api_url=cfg.centrifugo_api_url,
                    api_key=cfg.centrifugo_api_key.get_secret_value(),
                )
                bridge = CoalescingRealtimeBridge(
                    bus=bus,
                    publisher=publisher,
                    consumer_name=worker_id,
                    public_coalesce_ms=150,
                )
                await bridge.initialize()
                while not stop_event.is_set():
                    try:
                        await bridge.forward_once(count=200, block_ms=100, flush_public=True)
                        xlen = await redis_client.xlen(DEFAULT_STREAM_KEY)
                        QUEUE_BACKLOG_SIZE.labels(queue="realtime_events").set(float(xlen))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "publisher_forward_error",
                            error_type=type(exc).__name__,
                        )
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                return

            if role == "engine-worker":
                import json

                from alphalynx_engine.core.events import BarEvent
                from alphalynx_engine.market_data.live_feed import fetch_live_klines
                import httpx
                from decimal import Decimal
                from alphalynx_engine.core.aux_provider import EngineAuxiliaryProvider, parse_quotes_summary
                from alphalynx_engine.core.events import BarEvent, FundingEvent, OrderBookEvent, TickEvent, TimerEvent
                from alphalynx_engine.market_data.live_feed import fetch_live_klines
                from alphalynx_engine.market_data.storage import redis_latest_key
                from alphalynx_engine.quant.auto_trainer import (
                    DEMO_ARENA_REPORT_PATH,
                    build_demo_arena_leaderboard,
                    run_closed_loop_demo_training_and_benchmark,
                )
                from alphalynx_engine.risk.models import RiskPolicy
                from alphalynx_shared.enums import MarketType, TradingMode

                kms = build_master_key_provider(cfg)
                decryptor = EngineAccountDecryptor(EnvelopeCipher(kms), service_name="engine")
                shield = LynxShield(signing_secret=cfg.jwt_secret_key.get_secret_value())
                manager = BotWorkerManager(
                    worker_id=worker_id,
                    redis_client=redis_client,
                    session_factory=session_factory,
                    decryptor=decryptor,
                    normalizer=normalizer,
                    shield=shield,
                )
                aux_provider = EngineAuxiliaryProvider()
                aux_http = httpx.AsyncClient(timeout=8.0, follow_redirects=True)
                close_callbacks.append(aux_http.aclose)
                from alphalynx_engine.ai.client import DeepSeekClient
                from alphalynx_engine.quant.auto_trainer import DEFAULT_REPORT_PATH

                ds_live_key = cfg.deepseek_api_key.get_secret_value().strip()
                deepseek_live_client = (
                    DeepSeekClient(
                        api_key=ds_live_key,
                        base_url=cfg.deepseek_base_url,
                        model=cfg.deepseek_model or "deepseek-chat",
                        timeout_seconds=12.0,
                    )
                    if ds_live_key
                    else None
                )
                local_moe_live_ready = False
                if DEFAULT_REPORT_PATH.exists():
                    with contextlib.suppress(Exception):
                        rep_doc = json.loads(DEFAULT_REPORT_PATH.read_text(encoding="utf-8"))
                        local_moe_live_ready = bool(rep_doc.get("live_ready", False))

                loop_tick = 0
                trainer_task: asyncio.Task[Any] | None = None
                last_train_ts = 0.0
                last_closed_bar_ms_by_bot_sym: dict[tuple[str, str, str], int] = {}

                async def _run_trainer_job() -> None:
                    try:
                        from alphalynx_engine.ai.client import DeepSeekClient

                        ds_key = cfg.deepseek_api_key.get_secret_value().strip()
                        teacher_llm = (
                            DeepSeekClient(
                                api_key=ds_key,
                                base_url=cfg.deepseek_base_url,
                                model=cfg.deepseek_model,
                                timeout_seconds=18.0,
                            )
                            if (ds_key and cfg.ai_provider == "deepseek")
                            else None
                        )
                        arena_lb = await _refresh_demo_arena_leaderboard()
                        rep = await run_closed_loop_demo_training_and_benchmark(
                            demo_arena=arena_lb,
                            llm_client=teacher_llm,
                            enable_llm_distill=bool(teacher_llm is not None),
                        )
                        await redis_client.set(
                            "quant:auto_trainer:latest",
                            json.dumps(rep.to_dict(), ensure_ascii=False, separators=(",", ":")),
                            ex=86400,
                        )
                        nonlocal local_moe_live_ready
                        local_moe_live_ready = bool(rep.live_ready)
                        if rep.promoted:
                            reloaded = 0
                            for rt in list(manager._runtimes.values()):
                                fn = getattr(rt.strategy, "reload_moe_model", None)
                                if callable(fn) and fn():
                                    reloaded += 1
                            logger.info("auto_trainer_hot_reloaded_runtimes", count=reloaded)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("auto_trainer_bg_error", error=str(exc))

                async def _refresh_demo_arena_leaderboard() -> dict[str, Any]:
                    async with session_factory() as session:
                        demo_bots = (
                            await session.scalars(
                                select(Bot).where(
                                    Bot.exchange == "okx",
                                    Bot.environment == "demo",
                                )
                            )
                        ).all()
                        demo_ids = [b.id for b in demo_bots]
                        demo_fills: list[BotFill] = []
                        if demo_ids:
                            demo_fills = list(
                                (
                                    await session.scalars(
                                        select(BotFill).where(BotFill.bot_id.in_(demo_ids))
                                    )
                                ).all()
                            )
                    lb = build_demo_arena_leaderboard(demo_bots, demo_fills, window_days=7)
                    payload = json.dumps(lb, ensure_ascii=False, separators=(",", ":"))
                    await redis_client.set("quant:demo_arena:leaderboard", payload, ex=3600)
                    with contextlib.suppress(OSError):
                        DEMO_ARENA_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
                        DEMO_ARENA_REPORT_PATH.write_text(
                            json.dumps(lb, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                    return lb

                while not stop_event.is_set():
                    try:
                        await manager.beat_heartbeat()
                        await manager.refresh_cluster_workers()
                        await manager.consume_commands_once()

                        # 模拟盘/测试网永不自动停机：定期自动唤醒被风控或对账冲突暂停的训练机器人
                        if loop_tick % 30 == 0:
                            async with session_factory() as session, session.begin():
                                auto_paused = (
                                    await session.scalars(
                                        select(Bot).where(
                                            Bot.environment != "live",
                                            Bot.status.in_(["paused", "circuit_broken"]),
                                        )
                                    )
                                ).all()
                                for pbot in auto_paused:
                                    pbot.status = "running"
                                    pbot.peak_equity_usdt = max(
                                        pbot.current_equity_usdt or Decimal("0"),
                                        pbot.allocated_equity_usdt or Decimal("50"),
                                    )
                                    pbot.daily_pnl_usdt = Decimal("0")
                                    logger.info("demo_bot_auto_resumed_for_training", bot_id=str(pbot.id), name=pbot.name)

                        async with session_factory() as session:
                            active_bots = (
                                await session.scalars(
                                    select(Bot).where(Bot.status.in_(["running", "paper"]))
                                )
                            ).all()
                            BOTS_STATUS_GAUGE.labels(status="active", environment="all").set(
                                float(len(active_bots))
                            )

                        # 启动/巡检期间自动托管尚未加载的活跃机器人（保障重启恢复与无缝运行）
                        if loop_tick % 10 == 0:
                            for abot in active_bots:
                                bid = str(abot.id)
                                if bid not in manager._runtimes and manager.owns_bot(bid):
                                    try:
                                        from alphalynx_shared.types import to_decimal as _to_dec

                                        mode_val = TradingMode(abot.trading_mode or "steady")
                                        if mode_val == TradingMode.AI_MANAGED or abot.strategy_code == "hedge_breakout_pyramid":
                                            raw_lev = (abot.strategy_params or {}).get("leverage") if isinstance(abot.strategy_params, dict) else None
                                            dyn_enabled = bool((abot.strategy_params or {}).get("dynamic_leverage_enabled", True)) if isinstance(abot.strategy_params, dict) else True
                                            raw_max_dyn = (abot.strategy_params or {}).get("max_dynamic_leverage") if isinstance(abot.strategy_params, dict) else None
                                            bot_lev = Decimal("15") if dyn_enabled else Decimal("5")
                                            if raw_max_dyn is not None:
                                                with contextlib.suppress(Exception):
                                                    bot_lev = min(Decimal("20"), max(Decimal("5"), _to_dec(raw_max_dyn)))
                                            elif raw_lev is not None and not dyn_enabled:
                                                with contextlib.suppress(Exception):
                                                    bot_lev = min(Decimal("15"), max(Decimal("5"), _to_dec(raw_lev)))
                                            is_micro = (abot.allocated_equity_usdt or Decimal("0")) <= Decimal("30")
                                            pol = RiskPolicy.from_mode(
                                                mode_val,
                                                max_leverage=bot_lev,
                                                risk_per_trade_pct=Decimal("5.5") if is_micro else Decimal("4.0"),
                                                daily_loss_limit_pct=Decimal("15") if is_micro else Decimal("8"),
                                                max_drawdown_limit_pct=Decimal("30") if is_micro else Decimal("20"),
                                            )
                                        else:
                                            pol = RiskPolicy.from_mode(mode_val)
                                        await manager.start_bot(
                                            abot, policy=pol, reason="worker_auto_sync"
                                        )
                                    except Exception as exc:  # noqa: BLE001
                                        logger.warning(
                                            "engine_worker_start_bot_failed",
                                            bot_id=bid,
                                            exchange=abot.exchange,
                                            env=abot.environment,
                                            error=str(exc),
                                        )

                        # 每 30 秒读取新闻动荡度 + 最新 K 线喂给全部运行中机器人（真实驱动托管策略下单）
                        if loop_tick % 15 == 0 and manager._runtimes:
                            news_raw = await redis_client.get("datahub:news:latest")
                            news_patch: dict[str, Any] = {}
                            if news_raw:
                                with contextlib.suppress(Exception):
                                    npayload = json.loads(
                                        news_raw.decode()
                                        if isinstance(news_raw, bytes)
                                        else str(news_raw)
                                    )
                                    news_patch = {
                                        "news_risk_multiplier": str(
                                            npayload.get("recommended_risk_multiplier", 1.0)
                                        ),
                                        "halt_new_longs_on_news": bool(
                                            npayload.get("halt_new_longs", False)
                                        ),
                                        "news_sentiment_score": str(
                                            npayload.get("avg_sentiment_score", 0.0)
                                        ),
                                    }

                            quotes_summary = parse_quotes_summary(
                                await redis_client.get("market:latest:quotes_summary")
                            )
                            user_bound_exchanges: dict[str, list[str]] = {}
                            with contextlib.suppress(Exception):
                                async with session_factory() as session:
                                    acc_rows = (
                                        await session.scalars(
                                            select(ExchangeAccount).where(
                                                ExchangeAccount.status == "active"
                                            )
                                        )
                                    ).all()
                                    for acc_row in acc_rows:
                                        user_bound_exchanges.setdefault(
                                            str(acc_row.user_id), []
                                        ).append(acc_row.exchange)

                            kline_cache: dict[tuple[str, str, str, str], list[Any]] = {}
                            ob_cache: dict[tuple[str, str], OrderBookEvent | None] = {}
                            for runtime in list(manager._runtimes.values()):
                                if runtime.bot.status not in {"running", "paper"}:
                                    continue
                                if news_patch and runtime.bot.strategy_code == "ai_autopilot_trader":
                                    with contextlib.suppress(Exception):
                                        runtime.strategy.update_params(news_patch)
                                if runtime.bot.strategy_code == "ai_autopilot_trader":
                                    runtime.ctx.set_auxiliary_data(
                                        "local_moe_live_ready", local_moe_live_ready
                                    )
                                    if (
                                        str(runtime.bot.environment or "").lower() == "live"
                                        and deepseek_live_client is not None
                                    ):
                                        runtime.ctx.set_auxiliary_data(
                                            "deepseek_live_client", deepseek_live_client
                                        )
                                with contextlib.suppress(Exception):
                                    await aux_provider.populate_runtime_aux(
                                        runtime=runtime,
                                        quotes_summary=quotes_summary,
                                        bound_exchanges=user_bound_exchanges.get(
                                            str(runtime.bot.user_id)
                                        ),
                                        http_client=aux_http,
                                    )
                                raw_tf = (runtime.bot.strategy_params or {}).get("timeframe")
                                raw_env = str(runtime.bot.environment or "live").strip().lower()
                                kline_env = raw_env if raw_env in {"demo", "testnet"} else "live"
                                base_syms = list(
                                    runtime.bot.symbols_json
                                    or ([runtime.bot.symbol] if runtime.bot.symbol else ["BTC/USDT:USDT"])
                                )
                                sp_cfg = (
                                    runtime.bot.strategy_params
                                    if isinstance(runtime.bot.strategy_params, dict)
                                    else {}
                                )
                                if "auto_rotate_universe" in sp_cfg:
                                    is_auto_rotate = bool(sp_cfg.get("auto_rotate_universe"))
                                else:
                                    is_auto_rotate = (
                                        runtime.bot.strategy_code
                                        in {"ai_autopilot_trader", "lightweight_quant_alpha"}
                                        or str(runtime.bot.symbol or "").upper()
                                        in {"AUTO", "SMART", ""}
                                    )
                                open_pos_syms = [
                                    s for s, q in runtime.ctx.get_all_positions().items() if q != Decimal("0")
                                ]
                                bot_syms: list[str] = []
                                for s in open_pos_syms:
                                    if s not in bot_syms:
                                        bot_syms.append(s)
                                if is_auto_rotate:
                                    is_perp_bot = str(runtime.bot.market_type or "").lower() != "spot"
                                    is_micro_cap = (runtime.bot.allocated_equity_usdt or Decimal("0")) <= Decimal("25")
                                    radar_candidates: list[str] = []
                                    with contextlib.suppress(Exception):
                                        raw_radar = await redis_client.get("radar:latest:live_opportunities")
                                        if raw_radar:
                                            rad_items = json.loads(
                                                raw_radar.decode() if isinstance(raw_radar, bytes) else str(raw_radar)
                                            )
                                            if isinstance(rad_items, list):
                                                for item in sorted(
                                                    rad_items,
                                                    key=lambda x: float(x.get("score") or 0),
                                                    reverse=True,
                                                ):
                                                    rsym = str(item.get("symbol") or "").strip()
                                                    if not rsym:
                                                        continue
                                                    norm_s = (
                                                        rsym
                                                        if (not is_perp_bot and ":" not in rsym)
                                                        else (
                                                            f"{rsym.split('/')[0]}/USDT:USDT"
                                                            if is_perp_bot
                                                            else rsym.split(":")[0]
                                                        )
                                                    )
                                                    if is_micro_cap and is_perp_bot and norm_s.startswith(("BTC/", "BNB/", "LTC/")):
                                                        continue
                                                    if norm_s not in radar_candidates:
                                                        radar_candidates.append(norm_s)
                                    fallback_pool = (
                                        ["DOGE/USDT:USDT", "SOL/USDT:USDT", "XRP/USDT:USDT", "SUI/USDT:USDT", "ETH/USDT:USDT", "AVAX/USDT:USDT"]
                                        if (is_perp_bot and is_micro_cap)
                                        else (
                                            ["BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT", "DOGE/USDT:USDT", "XRP/USDT:USDT"]
                                            if is_perp_bot
                                            else ["BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT"]
                                        )
                                    )
                                    for s in [*radar_candidates, *base_syms, *fallback_pool]:
                                        if str(s).upper() in {"AUTO", "SMART", ""}:
                                            continue
                                        if s not in bot_syms:
                                            bot_syms.append(s)
                                        if len(bot_syms) >= 6:
                                            break
                                else:
                                    pair_extra = []
                                    if runtime.bot.strategy_code == "hedge_breakout_pyramid" and isinstance(runtime.bot.strategy_params, dict):
                                        for pk in ("long_symbol", "short_symbol"):
                                            pv = str(runtime.bot.strategy_params.get(pk) or "").strip()
                                            if pv:
                                                pair_extra.append(pv)
                                    for s in [*pair_extra, *base_syms]:
                                        if s not in bot_syms:
                                            bot_syms.append(s)
                                        if len(bot_syms) >= 6:
                                            break
                                if not bot_syms:
                                    bot_syms = ["SOL/USDT:USDT"]
                                runtime.ctx.symbols = list(bot_syms)
                                bid_str = str(runtime.bot.id)
                                bars_1h: list[Any] | None = None
                                tf_norm = str(raw_tf or "smart").strip().lower()
                                if tf_norm in {"", "smart", "auto"} and bot_syms:
                                    ck_1h = (runtime.bot.exchange, kline_env, bot_syms[0], "1h")
                                    if ck_1h not in kline_cache:
                                        kline_cache[ck_1h] = await fetch_live_klines(
                                            exchange=runtime.bot.exchange,
                                            symbol=bot_syms[0],
                                            timeframe="1h",
                                            limit=80,
                                            env=kline_env,
                                            http_client=aux_http,
                                        )
                                    bars_1h = kline_cache[ck_1h]
                                tf, tf_reason, tf_is_smart = resolve_configured_timeframe(
                                    raw_tf,
                                    runtime.bot.strategy_code,
                                    bars_1h=bars_1h,
                                    trading_mode=str(runtime.bot.trading_mode or "steady"),
                                )
                                runtime.ctx.set_auxiliary_data("smart_timeframe", tf)
                                runtime.ctx.set_auxiliary_data("smart_timeframe_reason", tf_reason)
                                runtime.ctx.set_auxiliary_data("smart_timeframe_auto", tf_is_smart)
                                runtime.ctx.set_auxiliary_data(
                                    "configured_timeframe",
                                    tf_norm if tf_norm else "smart",
                                )
                                for sym in bot_syms:
                                    ck = (runtime.bot.exchange, kline_env, sym, tf)
                                    if ck not in kline_cache:
                                        kline_cache[ck] = await fetch_live_klines(
                                            exchange=runtime.bot.exchange,
                                            symbol=sym,
                                            timeframe=tf,
                                            limit=80,
                                            env=kline_env,
                                            http_client=aux_http,
                                        )
                                    bars = kline_cache[ck]
                                    if bars:
                                        closed_bars = bars[:-1] if len(bars) >= 2 else bars
                                        if len(runtime.ctx.get_klines(sym, limit=65, timeframe=tf)) < 65:
                                            for kb in closed_bars[:-1]:
                                                runtime.ctx.ingest_bar(
                                                    BarEvent(
                                                        exchange=runtime.bot.exchange,
                                                        symbol=sym,
                                                        timeframe=tf,
                                                        open_time_ms=int(kb.timestamp.timestamp() * 1000),
                                                        open=kb.open,
                                                        high=kb.high,
                                                        low=kb.low,
                                                        close=kb.close,
                                                        volume=kb.volume,
                                                        is_closed=True,
                                                    )
                                                )
                                        closed_kb = closed_bars[-1]
                                        closed_ts_ms = int(closed_kb.timestamp.timestamp() * 1000)
                                        live_kb = bars[-1]
                                        live_ts_ms = int(live_kb.timestamp.timestamp() * 1000)
                                        try:
                                            # 仅当真正有新的已闭合 K 线产生时才触发 on_bar，彻底消除盘中 30s 噪音重复喂数与频繁搓澡刷手续费
                                            if last_closed_bar_ms_by_bot_sym.get((bid_str, sym, tf)) != closed_ts_ms:
                                                last_closed_bar_ms_by_bot_sym[(bid_str, sym, tf)] = closed_ts_ms
                                                await runtime.dispatch_event(
                                                    BarEvent(
                                                        exchange=runtime.bot.exchange,
                                                        symbol=sym,
                                                        timeframe=tf,
                                                        open_time_ms=closed_ts_ms,
                                                        open=closed_kb.open,
                                                        high=closed_kb.high,
                                                        low=closed_kb.low,
                                                        close=closed_kb.close,
                                                        volume=closed_kb.volume,
                                                        is_closed=True,
                                                    )
                                                )
                                            await runtime.dispatch_event(
                                                TickEvent(
                                                    exchange=runtime.bot.exchange,
                                                    symbol=sym,
                                                    last=live_kb.close,
                                                    volume_24h=live_kb.volume,
                                                    ts_ms=int(time.time() * 1000),
                                                )
                                            )
                                            # 仅在实盘或有独立环境盘口时分发盘口快照，禁止用实盘 Redis 盘口污染模拟盘/测试网价格
                                            if kline_env == "live":
                                                ob_key = (runtime.bot.exchange, sym)
                                                if ob_key not in ob_cache:
                                                    ob_event: OrderBookEvent | None = None
                                                    raw_ob = await redis_client.get(
                                                        redis_latest_key("orderbook", runtime.bot.exchange, sym)
                                                    ) or await redis_client.get(
                                                        redis_latest_key("orderbook", "okx", sym)
                                                    )
                                                    if raw_ob:
                                                        with contextlib.suppress(Exception):
                                                            ob_doc = json.loads(
                                                                raw_ob.decode()
                                                                if isinstance(raw_ob, bytes)
                                                                else str(raw_ob)
                                                            )
                                                            bids = tuple(
                                                                (
                                                                    Decimal(str(b["price"] if isinstance(b, dict) else b[0])),
                                                                    Decimal(str(b["size"] if isinstance(b, dict) else b[1])),
                                                                )
                                                                for b in (ob_doc.get("bids") or [])[:10]
                                                            )
                                                            asks = tuple(
                                                                (
                                                                    Decimal(str(a["price"] if isinstance(a, dict) else a[0])),
                                                                    Decimal(str(a["size"] if isinstance(a, dict) else a[1])),
                                                                )
                                                                for a in (ob_doc.get("asks") or [])[:10]
                                                            )
                                                            if bids and asks:
                                                                ob_event = OrderBookEvent(
                                                                    exchange=runtime.bot.exchange,
                                                                    symbol=sym,
                                                                    bids=bids,
                                                                    asks=asks,
                                                                    ts_ms=int(ob_doc.get("timestamp_ms") or live_ts_ms),
                                                                )
                                                    ob_cache[ob_key] = ob_event
                                                if ob_cache.get(ob_key) is not None:
                                                    await runtime.dispatch_event(ob_cache[ob_key])  # type: ignore[arg-type]

                                            fr_map = runtime.ctx.get_auxiliary_data("funding_rates") or {}
                                            perp_lookup = sym if ":" in sym else f"{sym.split('/')[0]}/USDT:USDT"
                                            fr_val = fr_map.get(perp_lookup) or fr_map.get(sym)
                                            if fr_val is not None:
                                                await runtime.dispatch_event(
                                                    FundingEvent(
                                                        exchange=runtime.bot.exchange,
                                                        symbol=sym,
                                                        funding_rate=Decimal(str(fr_val)),
                                                        mark_price=live_kb.close,
                                                        ts_ms=live_ts_ms,
                                                    )
                                                )
                                            await runtime.dispatch_event(
                                                TimerEvent(
                                                    timer_id=f"tick-{loop_tick}",
                                                    interval_seconds=30,
                                                    fired_at_ms=int(time.time() * 1000),
                                                )
                                            )
                                        except Exception as exc:  # noqa: BLE001
                                            logger.warning(
                                                "engine_worker_dispatch_bar_failed",
                                                bot_id=bid_str,
                                                symbol=sym,
                                                error=str(exc),
                                            )
                        elif loop_tick % 3 == 0 and manager._runtimes:
                            # 高频（每6秒）驱动实时 TickEvent：实盘读 Redis 最新 Ticker；模拟盘/测试网隔离拉取对应环境真实盘口价格，严禁拿实盘价格污染模拟盘
                            demo_tk_cache: dict[tuple[str, str, str], Decimal] = {}
                            for runtime in list(manager._runtimes.values()):
                                if runtime.bot.status not in {"running", "paper"}:
                                    continue
                                r_env = str(runtime.bot.environment or "live").strip().lower()
                                bot_syms = list(
                                    runtime.ctx.symbols
                                    or runtime.bot.symbols_json
                                    or ([runtime.bot.symbol] if runtime.bot.symbol else [])
                                )[:6]
                                for sym in bot_syms:
                                    with contextlib.suppress(Exception):
                                        if r_env in {"demo", "testnet"}:
                                            # 仅在有持仓时做 6 秒级隔离行情跟踪，空仓无需高频刷公共接口
                                            if runtime.ctx.get_position(sym) == Decimal("0"):
                                                continue
                                            dk = (runtime.bot.exchange, r_env, sym)
                                            if dk not in demo_tk_cache and runtime.bot.exchange == "okx":
                                                inst = sym.split(":")[0].replace("/", "-") + ("-SWAP" if ":" in sym else "")
                                                tk_r = await aux_http.get(
                                                    "https://www.okx.com/api/v5/market/ticker",
                                                    params={"instId": inst},
                                                    headers={"x-simulated-trading": "1"},
                                                    timeout=2.0,
                                                )
                                                tk_rows = (tk_r.json() or {}).get("data") or [] if tk_r.status_code == 200 else []
                                                if tk_rows and tk_rows[0].get("last"):
                                                    demo_tk_cache[dk] = Decimal(str(tk_rows[0]["last"]))
                                            if dk in demo_tk_cache:
                                                await runtime.dispatch_event(
                                                    TickEvent(
                                                        exchange=runtime.bot.exchange,
                                                        symbol=sym,
                                                        last=demo_tk_cache[dk],
                                                        ts_ms=int(time.time() * 1000),
                                                    )
                                                )
                                            continue
                                        raw_tk = await redis_client.get(
                                            redis_latest_key("ticker", runtime.bot.exchange, sym)
                                        ) or await redis_client.get(
                                            redis_latest_key("ticker", "okx", sym)
                                        )
                                        if raw_tk:
                                            tk_doc = json.loads(
                                                raw_tk.decode() if isinstance(raw_tk, bytes) else str(raw_tk)
                                            )
                                            last_px = tk_doc.get("last") or tk_doc.get("mark_price")
                                            if last_px is not None:
                                                await runtime.dispatch_event(
                                                    TickEvent(
                                                        exchange=runtime.bot.exchange,
                                                        symbol=sym,
                                                        last=Decimal(str(last_px)),
                                                        ts_ms=int(tk_doc.get("timestamp_ms") or time.time() * 1000),
                                                    )
                                                )

                        # 每 30 轮 (~60s) 对所有实盘/官方模拟盘运行中机器人执行 SSOT 交易所对账并刷新 7 天模拟盘赛马榜
                        if loop_tick % 30 == 0 and manager._runtimes:
                            with contextlib.suppress(Exception):
                                await manager.reconcile_all_active_bots()
                            with contextlib.suppress(Exception):
                                await _refresh_demo_arena_leaderboard()

                        # 每 25 分钟后台非阻塞运行一轮自研 MoE 强化训练 + 防亏损门控验证（DeepSeek 蒸馏受 12h 冷却节流保护）
                        now_mono = time.monotonic()
                        if (
                            (last_train_ts == 0.0 and loop_tick >= 15)
                            or (now_mono - last_train_ts >= 25 * 60)
                        ) and (trainer_task is None or trainer_task.done()):
                            last_train_ts = now_mono
                            trainer_task = asyncio.create_task(_run_trainer_job())

                        loop_tick += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "engine_worker_loop_error",
                            worker_id=worker_id,
                            error_type=type(exc).__name__,
                        )
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                if trainer_task is not None and not trainer_task.done():
                    trainer_task.cancel()
                return

            if role == "streams":
                import json

                kms = build_master_key_provider(cfg)
                decryptor = EngineAccountDecryptor(EnvelopeCipher(kms), service_name="engine")
                pool = PrivateStreamPoolManager(
                    worker_id=worker_id,
                    cluster_nodes=[worker_id],
                    redis_client=redis_client,
                    decryptor=decryptor,
                    normalizer=normalizer,
                    snapshots=snapshots,
                    session_factory=session_factory,
                    reconcile_interval_seconds=float(cfg.private_reconcile_interval_seconds),
                    wallet_scan_interval_seconds=20.0,
                    bills_interval_seconds=600.0,
                )
                close_callbacks.append(pool.shutdown)
                stream_cmd_key = "alphalynx:streams:commands"
                with contextlib.suppress(Exception):
                    await redis_client.xgroup_create(
                        name=stream_cmd_key, groupname="streams-workers", id="0-0", mkstream=True
                    )
                sync_tick = 0
                while not stop_event.is_set():
                    try:
                        # 1. 每 5 秒刷新一次活跃账户（新绑定 API Key <= 5s 建立私有流）
                        if sync_tick % 5 == 0:
                            async with session_factory() as session:
                                accounts = (
                                    await session.scalars(
                                        select(ExchangeAccount).where(
                                            ExchangeAccount.status == "active"
                                        )
                                    )
                                ).all()
                            await pool.sync_accounts(list(accounts))

                        # 2. 消费「立即同步」命令，瞬间拉取全钱包/持仓/挂单/账单
                        cmd_rows = await redis_client.xreadgroup(
                            groupname="streams-workers",
                            consumername=worker_id,
                            streams={stream_cmd_key: ">"},
                            count=20,
                            block=100,
                        )
                        ack_ids: list[str] = []
                        for _sname, entries in cmd_rows or []:
                            for raw_id, fields in entries:
                                eid = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
                                ack_ids.append(eid)
                                raw_cmd = fields.get(b"command") or fields.get("command")
                                if not raw_cmd:
                                    continue
                                if isinstance(raw_cmd, bytes):
                                    raw_cmd = raw_cmd.decode("utf-8")
                                cmd_doc = json.loads(str(raw_cmd))
                                if cmd_doc.get("action") == "sync_account" and cmd_doc.get("account_id"):
                                    await pool.force_sync_account(str(cmd_doc["account_id"]))
                        if ack_ids:
                            await redis_client.xack(stream_cmd_key, "streams-workers", *ack_ids)
                        sync_tick += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "private_streams_sync_error",
                            error_type=type(exc).__name__,
                        )
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                return

            if role == "market-data":
                import json
                from datetime import UTC, datetime
                from decimal import Decimal

                import httpx

                from alphalynx_engine.exchanges.types import OrderBookLevel, OrderBookSnapshot, TickerInfo
                from alphalynx_engine.market_data.live_feed import (
                    TRACKED_MARKETS,
                    fetch_live_klines,
                    fetch_live_multi_exchange_quotes,
                    fetch_live_orderbook,
                    fetch_live_trades,
                )

                store = MarketDataStore(
                    redis_client=redis_client,
                    bus=bus,
                    seq_tracker=seq_tracker,
                    session_factory=session_factory,
                )
                collector = CcxtProMarketCollector(store=store)
                close_callbacks.append(collector.close)
                http_cli = httpx.AsyncClient(timeout=8.0, follow_redirects=True)
                close_callbacks.append(http_cli.aclose)
                cycle = 0
                default_hot: list[tuple[str, str]] = [
                    ("okx", "BTC/USDT:USDT"),
                    ("okx", "ETH/USDT:USDT"),
                    ("okx", "SOL/USDT:USDT"),
                    ("okx", "BTC/USDT"),
                    ("okx", "ETH/USDT"),
                ]

                async def _collect_hot_targets() -> list[tuple[str, str]]:
                    targets: list[tuple[str, str]] = []
                    seen: set[tuple[str, str]] = set()
                    now_ts = time.time()
                    # 读取前端或运行中机器人注册的热点监听标的（180s TTL，按最近活跃时间倒序优先）
                    raw_hot = await redis_client.hgetall("market:hot_watch")
                    hot_items: list[tuple[float, str]] = []
                    for raw_k, raw_v in (raw_hot or {}).items():
                        key_s = raw_k.decode() if isinstance(raw_k, bytes) else str(raw_k)
                        ts_s = raw_v.decode() if isinstance(raw_v, bytes) else str(raw_v)
                        try:
                            ts_f = float(ts_s)
                            if now_ts - ts_f > 180.0:
                                await redis_client.hdel("market:hot_watch", key_s)
                                continue
                            hot_items.append((ts_f, key_s))
                        except Exception:
                            continue
                    hot_items.sort(key=lambda x: x[0], reverse=True)
                    for _, key_s in hot_items:
                        if "|" in key_s:
                            ex_part, sym_part = key_s.split("|", 1)
                            pair = (ex_part.strip().lower(), sym_part.strip().upper())
                            if pair not in seen:
                                seen.add(pair)
                                targets.append(pair)
                    # 同时覆盖数据库中当前正在运行的机器人标的
                    if cycle % 10 == 0:
                        with contextlib.suppress(Exception):
                            async with session_factory() as session:
                                run_bots = (
                                    await session.scalars(
                                        select(Bot).where(Bot.status.in_(["running", "paper"]))
                                    )
                                ).all()
                            for rb in run_bots:
                                for bsym in (rb.symbols_json or [rb.symbol])[:2]:
                                    bpair = (rb.exchange.strip().lower(), str(bsym).strip().upper())
                                    if bpair not in seen:
                                        seen.add(bpair)
                                        targets.append(bpair)
                                    await redis_client.hset(
                                        "market:hot_watch", f"{bpair[0]}|{bpair[1]}", str(now_ts)
                                    )
                    for dpair in default_hot:
                        if dpair not in seen:
                            seen.add(dpair)
                            targets.append(dpair)
                    return targets[:10]

                async def _sync_symbol_realtime(ex_name: str, sym: str, fetch_kline: bool) -> None:
                    ob_res, tr_res = await asyncio.gather(
                        fetch_live_orderbook(exchange=ex_name, symbol=sym, limit=15, http_client=http_cli),
                        fetch_live_trades(exchange=ex_name, symbol=sym, limit=25, http_client=http_cli),
                        return_exceptions=True,
                    )
                    if isinstance(ob_res, dict) and (ob_res.get("bids") or ob_res.get("asks")):
                        bids = tuple(
                            OrderBookLevel(
                                price=Decimal(str(b["price"])), amount=Decimal(str(b["size"]))
                            )
                            for b in ob_res.get("bids") or []
                        )
                        asks = tuple(
                            OrderBookLevel(
                                price=Decimal(str(a["price"])), amount=Decimal(str(a["size"]))
                            )
                            for a in ob_res.get("asks") or []
                        )
                        ts_ms = int(ob_res.get("timestamp_ms") or time.time() * 1000)
                        await store.publish_orderbook(
                            ex_name,
                            OrderBookSnapshot(
                                symbol=sym,
                                bids=bids,
                                asks=asks,
                                timestamp=datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC),
                            ),
                        )
                        # 同时由盘口中间价推算即时 Ticker 更新（保障 1s 级无间断跳价）
                        if bids and asks:
                            mid = (bids[0].price + asks[0].price) / Decimal("2")
                            await store.publish_ticker(
                                ex_name,
                                TickerInfo(
                                    symbol=sym,
                                    last=mid,
                                    bid=bids[0].price,
                                    ask=asks[0].price,
                                    high_24h=None,
                                    low_24h=None,
                                    volume_24h=None,
                                    quote_volume_24h=None,
                                    timestamp=utc_now(),
                                ),
                            )
                    if isinstance(tr_res, list) and tr_res:
                        await store.publish_trades(ex_name, sym, tr_res)
                    if fetch_kline:
                        candles = await fetch_live_klines(
                            exchange=ex_name, symbol=sym, timeframe="15m", limit=3, http_client=http_cli
                        )
                        if candles:
                            await store.publish_ohlcv(ex_name, sym, "15m", candles, persist=False)

                while not stop_event.is_set():
                    try:
                        hot_targets = await _collect_hot_targets()
                        # 1. 每 1 秒：推送盘口深度 + 逐笔成交 + 实时盘中 K 线形成（每 2 秒同步一次 15m/1h forming bar）
                        await asyncio.gather(
                            *(
                                _sync_symbol_realtime(ex_n, sym_n, fetch_kline=(cycle % 2 == 0))
                                for ex_n, sym_n in hot_targets
                            ),
                            return_exceptions=True,
                        )

                        # 2. 每 2 秒：刷新全市场多所行情矩阵并广播至 public:market.quotes + 个币 Ticker（现货与合约同步推）
                        if cycle % 2 == 0:
                            fetched = await fetch_live_multi_exchange_quotes(http_client=http_cli)
                            summary = {
                                "updated_at_ms": fetched["updated_at_ms"],
                                "updated_at": fetched["updated_at"],
                                "quotes": fetched["quotes"],
                                "fear_greed": fetched.get("fear_greed"),
                            }
                            if summary["quotes"]:
                                await store.publish_quotes_summary(summary)
                            for ex_name, t_info in fetched.get("ticker_infos") or []:
                                await store.publish_ticker(ex_name, t_info)
                                if ":" in t_info.symbol:
                                    spot_sym = t_info.symbol.split(":", 1)[0]
                                    await store.publish_ticker(
                                        ex_name,
                                        TickerInfo(
                                            symbol=spot_sym,
                                            last=t_info.last,
                                            bid=t_info.bid,
                                            ask=t_info.ask,
                                            high_24h=t_info.high_24h,
                                            low_24h=t_info.low_24h,
                                            volume_24h=t_info.volume_24h,
                                            quote_volume_24h=t_info.quote_volume_24h,
                                            timestamp=t_info.timestamp,
                                        ),
                                    )

                        # 3. 每 30 秒：将主力品种最新 60 根 15m/1h K 线持久化至 TimescaleDB
                        if cycle % 30 == 0:
                            for spec in TRACKED_MARKETS[:6]:
                                for tf in ("15m", "1h"):
                                    candles = await fetch_live_klines(
                                        exchange="okx",
                                        symbol=spec.symbol,
                                        timeframe=tf,
                                        limit=60,
                                        http_client=http_cli,
                                    )
                                    if candles:
                                        await store.publish_ohlcv(
                                            "okx", spec.symbol, tf, candles, persist=True
                                        )
                        cycle += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "market_data_sync_error",
                            error_type=type(exc).__name__,
                            error=str(exc),
                        )
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=1.0)
                return

            if role == "pnl":
                from decimal import Decimal

                from alphalynx_engine.realtime.normalizer import StandardRealtimeEvent

                pnl_service = RealtimePnlService(
                    normalizer=normalizer,
                    session_factory=session_factory,
                )
                await bus.ensure_consumer_group("pnl-engine")

                async def _sync_accounts_to_pnl() -> None:
                    with contextlib.suppress(Exception):
                        async with session_factory() as session:
                            active_accounts = (
                                await session.scalars(
                                    select(ExchangeAccount).where(ExchangeAccount.status == "active")
                                )
                            ).all()
                        for acc in active_accounts:
                            acc_id = str(acc.id)
                            snap = await snapshots.get_full_account_snapshot(acc_id)
                            bals = snap.get("balances")
                            poss = snap.get("positions")
                            if bals:
                                await pnl_service.handle_event(
                                    StandardRealtimeEvent(
                                        type="balance_snapshot",
                                        exchange=acc.exchange,
                                        env=acc.env,
                                        account_id=acc_id,
                                        payload={"balances": bals},
                                        exchange_ts=0,
                                        recv_ts=0,
                                        seq=1,
                                        channel=f"user:{acc.user_id}",
                                        user_id=str(acc.user_id),
                                    ),
                                    tenant_id=str(acc.tenant_id),
                                )
                            if isinstance(poss, list):
                                await pnl_service.handle_event(
                                    StandardRealtimeEvent(
                                        type="position_snapshot",
                                        exchange=acc.exchange,
                                        env=acc.env,
                                        account_id=acc_id,
                                        payload={"positions": poss},
                                        exchange_ts=0,
                                        recv_ts=0,
                                        seq=2,
                                        channel=f"user:{acc.user_id}",
                                        user_id=str(acc.user_id),
                                    ),
                                    tenant_id=str(acc.tenant_id),
                                )

                await _sync_accounts_to_pnl()

                async def _consume_pnl_batch(envelopes: list[Any]) -> None:
                    for env in envelopes:
                        raw_p = env.payload if isinstance(env.payload, dict) else {}
                        if "type" in raw_p:
                            with contextlib.suppress(Exception):
                                std_ev = StandardRealtimeEvent.model_validate(raw_p)
                                await pnl_service.handle_event(std_ev)
                        elif getattr(env, "event_type", "") in {"ticker", "mark_price"}:
                            ex_n = str(raw_p.get("exchange") or "").strip().lower()
                            sym_n = str(raw_p.get("symbol") or "").strip()
                            raw_px = raw_p.get("mark_price") or raw_p.get("last")
                            if ex_n and sym_n and raw_px is not None:
                                with contextlib.suppress(Exception):
                                    px = Decimal(str(raw_px))
                                    if px > 0:
                                        pnl_service.update_mark_price(ex_n, sym_n, px)

                pnl_cycle = 0
                while not stop_event.is_set():
                    try:
                        await bus.pump_once(
                            group_name="pnl-engine",
                            consumer_name=worker_id,
                            handler=_consume_pnl_batch,
                            count=250,
                            block_ms=50,
                        )
                        if pnl_cycle > 0 and pnl_cycle % 150 == 0:
                            await _sync_accounts_to_pnl()
                        await pnl_service.flush_throttled()
                        await pnl_service.persist_minute_snapshots()
                        pnl_cycle += 1
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("pnl_flush_error", error_type=type(exc).__name__)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=0.2)
                return

            if role == "radar":
                import json

                import httpx

                from alphalynx_engine.datahub.news_feed import MarketNewsAggregator
                from alphalynx_engine.market_data.live_feed import scan_live_radar_opportunities
                from alphalynx_engine.radar.universe import publish_radar_updates

                http_cli = httpx.AsyncClient(timeout=12.0, follow_redirects=True)
                close_callbacks.append(http_cli.aclose)
                news_agg = MarketNewsAggregator.from_settings(cfg)
                radar_cycle = 0
                while not stop_event.is_set():
                    try:
                        res = await scan_live_radar_opportunities(http_client=http_cli)
                        opps = list(res.get("opportunities") or [])
                        reports = list(res.get("reports") or [])
                        if opps:
                            await redis_client.set(
                                "radar:latest:live_opportunities",
                                json.dumps(opps, separators=(",", ":")),
                                ex=120,
                            )
                        if reports:
                            await publish_radar_updates(
                                bus=bus,
                                seq_tracker=seq_tracker,
                                reports=reports,
                                now_ms=res["updated_at_ms"],
                            )
                        if radar_cycle % 25 == 0:
                            news_snap = await news_agg.collect_snapshot(http_client=http_cli)
                            if news_snap.total_deduped > 0:
                                await redis_client.set(
                                    "datahub:news:latest",
                                    json.dumps(news_snap.to_dict(), ensure_ascii=False, separators=(",", ":")),
                                    ex=1800,
                                )
                        radar_cycle += 1
                        RADAR_LAST_UPDATE_TS.set(time.time())
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "radar_scan_error",
                            error_type=type(exc).__name__,
                            error=str(exc),
                        )
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(stop_event.wait(), timeout=12.0)

        task = asyncio.create_task(_run_role_loop())
        logger.info("engine_role_started", role=role, env=cfg.env)
        try:
            yield
        finally:
            stop_event.set()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            for cb in close_callbacks:
                with contextlib.suppress(Exception):
                    await cb()
            if redis_client is not None:
                await redis_client.aclose()
            await db_engine.dispose()
            logger.info("engine_role_stopped", role=role, env=cfg.env)

    app = FastAPI(title=f"AlphaLynx · {role}", version="0.1.0", lifespan=lifespan)
    app.add_middleware(TraceIdMiddleware)

    @app.get("/healthz", response_model=ApiResponse[dict[str, Any]])
    async def healthz() -> ApiResponse[dict[str, Any]]:
        return success_response(
            {
                "status": "healthy",
                "role": role,
                "service": cfg.service_name,
                "shard": os.getenv("ALPHALYNX_SHARD_ID", "0"),
                "timestamp": utc_now().isoformat(),
            }
        )

    @app.get("/readyz", response_model=ApiResponse[dict[str, Any]])
    async def readyz() -> ApiResponse[dict[str, Any]]:
        return success_response(
            {"status": "ready", "role": role, "timestamp": utc_now().isoformat()}
        )

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="AlphaLynx Engine Role Runner")
    parser.add_argument("role", choices=VALID_ROLES)
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()

    app = create_role_app(args.role)
    uvicorn.run(app, host=args.host, port=args.port, log_config=None)


if __name__ == "__main__":
    main()
