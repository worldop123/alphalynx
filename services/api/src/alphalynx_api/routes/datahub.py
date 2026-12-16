"""DataHub 2.0 外部数据源健康看板、合成全景指标、宏观振幅统计、冷启动及数据集开放 API。"""

from typing import Any

from alphalynx_engine.datahub import (
    BLACK_SWAN_PACKS,
    BUILTIN_SYMBOL_LINEAGES,
    CollectorRegistry,
    ParquetColdArchiver,
    seed_datahub,
)
from alphalynx_shared.db.models import (
    AuditLog,
    BlackSwanScenario,
    DataCollectorHealth,
    DatahubDatasetVersion,
    DataQualityEvent,
    MacroEventImpactStat,
    OhlcvBar,
    SymbolLineageMapping,
    SyntheticPanoramicIndex,
)
from alphalynx_shared.enums import RoleCode
from alphalynx_shared.schemas import ApiResponse, success_response
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_api_settings,
    get_current_user,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.billing.entitlements import check_datahub_dataset_entitlement
from alphalynx_api.rate_limit import get_client_ip
from alphalynx_api.rbac import require_admin_totp, require_roles

datahub_router = APIRouter(prefix="/api/v1/datahub", tags=["datahub"])
admin_datahub_router = APIRouter(prefix="/api/admin/v1/datahub", tags=["admin-datahub"])
_ADMIN_OP_ROLE = require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR)
_ADMIN_READ_ROLE = require_roles(RoleCode.SUPER_ADMIN, RoleCode.OPERATOR, RoleCode.SUPPORT)


@datahub_router.get("/health", response_model=ApiResponse[list[dict[str, Any]]])
async def get_datahub_collectors_health(
    request: Request,
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询 DataHub 外部数据源采集器健康状态（未配付费 Key 时显示 skipped_no_key）。"""
    rows = (
        await session.scalars(
            select(DataCollectorHealth).order_by(DataCollectorHealth.collector_name.asc())
        )
    ).all()
    if rows:
        return success_response(
            [
                {
                    "collector_name": r.collector_name,
                    "category": r.category,
                    "status": r.status,
                    "requires_key": r.requires_key,
                    "has_key": r.has_key,
                    "circuit_open": r.circuit_open,
                    "records_ingested": r.records_ingested,
                    "last_success_at": (
                        r.last_success_at.isoformat() if r.last_success_at else None
                    ),
                    "last_error": r.last_error,
                }
                for r in rows
            ]
        )
    registry = CollectorRegistry.from_settings(get_api_settings(request))
    return success_response(
        [
            {
                "collector_name": h.collector_name,
                "category": h.category,
                "status": h.status,
                "requires_key": h.requires_key,
                "has_key": h.has_key,
                "circuit_open": h.circuit_open,
                "records_ingested": h.records_ingested,
                "last_success_at": (
                    h.last_success_at.isoformat() if h.last_success_at else None
                ),
                "last_error": h.last_error,
            }
            for h in registry.health_report()
        ]
    )


@datahub_router.get("/indices", response_model=ApiResponse[list[dict[str, Any]]])
async def get_panoramic_indices(
    request: Request,
    limit: int = Query(default=24, ge=1, le=500),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询实时计算与历史合成全景指标（全市场等权/山寨季/资金费率热力/25D Skew/期限结构/VRP）。"""
    import json
    from decimal import Decimal
    from alphalynx_engine.datahub.synthetic_indices import SyntheticIndexEngine

    live_items: list[dict[str, Any]] = []
    kv = getattr(request.app.state, "market_kv_store", None) or getattr(
        request.app.state, "kv_store", None
    )
    if kv is not None and hasattr(kv, "get"):
        try:
            raw_q = await kv.get("market:latest:quotes_summary")
            if raw_q:
                q_doc = json.loads(raw_q.decode("utf-8") if isinstance(raw_q, bytes) else str(raw_q))
                q_rows = q_doc.get("quotes") if isinstance(q_doc, dict) else None
                if isinstance(q_rows, list) and q_rows:
                    returns_by_sym: dict[str, Decimal] = {}
                    alt_returns: dict[str, Decimal] = {}
                    funding_oi: list[tuple[Decimal, Decimal]] = []
                    btc_ret = Decimal("0")
                    for qr in q_rows:
                        if not isinstance(qr, dict) or not qr.get("base"):
                            continue
                        base = str(qr["base"]).upper()
                        chg = Decimal(str(qr.get("change24h") or 0))
                        returns_by_sym[base] = chg
                        if base == "BTC":
                            btc_ret = chg
                        else:
                            alt_returns[base] = chg
                        fr_dec = Decimal(str(qr.get("fundingPct") or 0)) / Decimal("100")
                        oi_val = Decimal(str(qr.get("openInterestUsdt") or qr.get("volumeUsdt") or 0))
                        if oi_val > Decimal("0"):
                            funding_oi.append((fr_dec, oi_val))
                    if returns_by_sym:
                        snap = SyntheticIndexEngine.build_snapshot(
                            returns_pct_by_symbol=returns_by_sym,
                            btc_90d_return_pct=btc_ret,
                            alt_90d_returns_pct=alt_returns,
                            funding_with_oi=funding_oi,
                            put_25d_iv_pct=Decimal("0"),
                            call_25d_iv_pct=Decimal("0"),
                            near_atm_iv_pct=Decimal("0"),
                            far_atm_iv_pct=Decimal("0"),
                            realized_vol_30d_pct=Decimal("0"),
                        )
                        live_items.append(
                            {
                                "id": "live-computed",
                                "equal_weight_index": format(snap.equal_weight_index, "f"),
                                "altcoin_season_index": format(snap.altcoin_season_index, "f"),
                                "global_weighted_funding_heat": format(snap.global_weighted_funding_heat, "f"),
                                "opt_25d_skew": format(snap.opt_25d_skew, "f"),
                                "opt_term_structure_iv_diff": format(snap.opt_term_structure_iv_diff, "f"),
                                "opt_vrp": format(snap.opt_vrp, "f"),
                                "components": dict(snap.components),
                                "computed_at": snap.computed_at.isoformat(),
                            }
                        )
        except Exception:
            pass

    rows = (
        await session.scalars(
            select(SyntheticPanoramicIndex)
            .order_by(SyntheticPanoramicIndex.computed_at.desc())
            .limit(limit)
        )
    ).all()
    db_items = [
        {
            "id": str(r.id),
            "equal_weight_index": format(r.equal_weight_index, "f"),
            "altcoin_season_index": format(r.altcoin_season_index, "f"),
            "global_weighted_funding_heat": format(r.global_weighted_funding_heat, "f"),
            "opt_25d_skew": format(r.opt_25d_skew, "f"),
            "opt_term_structure_iv_diff": format(r.opt_term_structure_iv_diff, "f"),
            "opt_vrp": format(r.opt_vrp, "f"),
            "components": dict(r.components_json or {}),
            "computed_at": r.computed_at.isoformat(),
        }
        for r in rows
    ]
    return success_response((live_items + db_items)[:limit])


@datahub_router.get("/macro-impacts", response_model=ApiResponse[list[dict[str, Any]]])
async def get_macro_impact_stats(
    event_code: str | None = Query(default=None),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询 FOMC / CPI / 非农发布前后 1h / 4h / 24h 历史振幅与方向统计。"""
    stmt = select(MacroEventImpactStat)
    if event_code:
        stmt = stmt.where(MacroEventImpactStat.event_code == event_code.strip().upper())
    rows = (
        await session.scalars(
            stmt.order_by(
                MacroEventImpactStat.event_code.asc(),
                MacroEventImpactStat.asset_symbol.asc(),
                MacroEventImpactStat.window_label.asc(),
            )
        )
    ).all()
    return success_response(
        [
            {
                "event_code": r.event_code,
                "asset_symbol": r.asset_symbol,
                "window_label": r.window_label,
                "sample_count": r.sample_count,
                "avg_abs_move_pct": format(r.avg_abs_move_pct, "f"),
                "max_move_pct": format(r.max_move_pct, "f"),
                "up_probability_pct": format(r.up_probability_pct, "f"),
                "computed_at": r.computed_at.isoformat(),
            }
            for r in rows
        ]
    )


@datahub_router.get("/black-swans", response_model=ApiResponse[list[dict[str, Any]]])
async def list_black_swan_scenarios(
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询 5 大内置黑天鹅历史事件回放数据包（312/519/LUNA/FTX/日元套息）。"""
    rows = (
        await session.scalars(
            select(BlackSwanScenario).order_by(BlackSwanScenario.event_date.asc())
        )
    ).all()
    if rows:
        return success_response(
            [
                {
                    "code": r.code,
                    "title": r.title,
                    "event_date": r.event_date.isoformat(),
                    "btc_shock_pct": format(r.btc_shock_pct, "f"),
                    "eth_shock_pct": format(r.eth_shock_pct, "f"),
                    "funding_rate_shock": format(r.funding_rate_shock, "f"),
                    "delisted_symbols": list(r.delisted_symbols_json or []),
                    "bars_count": len(r.bars_sample_json or []),
                    "summary_zh": r.summary_zh,
                }
                for r in rows
            ]
        )
    return success_response(
        [
            {
                "code": p["code"],
                "title": p["title"],
                "event_date": p["event_date"].isoformat(),
                "btc_shock_pct": format(p["btc_shock_pct"], "f"),
                "eth_shock_pct": format(p["eth_shock_pct"], "f"),
                "funding_rate_shock": format(p["funding_rate_shock"], "f"),
                "delisted_symbols": list(p["delisted_symbols"]),
                "bars_count": 48,
                "summary_zh": p["summary_zh"],
            }
            for p in BLACK_SWAN_PACKS
        ]
    )


@datahub_router.get("/lineage", response_model=ApiResponse[list[dict[str, Any]]])
async def list_symbol_lineage_mappings(
    exchange: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    """查询已下架币种、合约改名与合并映射目录（防回测幸存者偏差）。"""
    stmt = select(SymbolLineageMapping)
    if exchange:
        stmt = stmt.where(SymbolLineageMapping.exchange == exchange.strip().lower())
    if status_filter:
        stmt = stmt.where(SymbolLineageMapping.status == status_filter.strip().lower())
    rows = (await session.scalars(stmt.order_by(SymbolLineageMapping.exchange.asc()))).all()
    if rows:
        return success_response(
            [
                {
                    "exchange": r.exchange,
                    "legacy_symbol": r.legacy_symbol,
                    "canonical_symbol": r.canonical_symbol,
                    "lineage_type": r.lineage_type,
                    "status": r.status,
                    "conversion_ratio": format(r.conversion_ratio, "f"),
                    "delisted_at": r.delisted_at.isoformat() if r.delisted_at else None,
                    "notes": r.notes,
                }
                for r in rows
            ]
        )
    return success_response(
        [
            {
                "exchange": s.exchange,
                "legacy_symbol": s.legacy_symbol,
                "canonical_symbol": s.canonical_symbol,
                "lineage_type": s.lineage_type,
                "status": s.status,
                "conversion_ratio": format(s.conversion_ratio, "f"),
                "delisted_at": s.delisted_at.isoformat() if s.delisted_at else None,
                "notes": s.notes,
            }
            for s in BUILTIN_SYMBOL_LINEAGES
            if (not exchange or s.exchange == exchange.strip().lower())
            and (not status_filter or s.status == status_filter.strip().lower())
        ]
    )


@datahub_router.get("/datasets/history", response_model=ApiResponse[dict[str, Any]])
async def query_cleaned_historical_dataset(
    exchange: str = Query(default="binance"),
    symbol: str = Query(default="BTC/USDT"),
    timeframe: str = Query(default="1h"),
    limit: int = Query(default=200, ge=1, le=2000),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """Elite/Team 专属：按套餐配额导出带数据集版本号的清洗后历史 K 线（含已下架标的）。"""
    await check_datahub_dataset_entitlement(session, tenant_id=ctx.tenant_id)
    ds = await session.scalar(
        select(DatahubDatasetVersion).order_by(DatahubDatasetVersion.created_at.desc()).limit(1)
    )
    bars = (
        await session.scalars(
            select(OhlcvBar)
            .where(
                OhlcvBar.exchange == exchange.strip().lower(),
                OhlcvBar.symbol == symbol.strip(),
                OhlcvBar.timeframe == timeframe.strip(),
            )
            .order_by(OhlcvBar.open_time.desc())
            .limit(limit)
        )
    ).all()
    ordered = list(reversed(bars))
    return success_response(
        {
            "dataset_version": ds.dataset_version if ds else "ds_v2_survivor_free_default",
            "includes_delisted": ds.includes_delisted if ds else True,
            "exchange": exchange.strip().lower(),
            "symbol": symbol.strip(),
            "timeframe": timeframe.strip(),
            "count": len(ordered),
            "bars": [
                {
                    "open_time": b.open_time.isoformat(),
                    "open": format(b.open, "f"),
                    "high": format(b.high, "f"),
                    "low": format(b.low, "f"),
                    "close": format(b.close, "f"),
                    "volume": format(b.volume, "f"),
                }
                for b in ordered
            ],
        }
    )


class ColdArchiveRequest(BaseModel):
    cutoff_days: int = Field(default=30, ge=1, le=365)
    exchange: str | None = None


@admin_datahub_router.post("/seed", response_model=ApiResponse[dict[str, Any]])
async def admin_seed_datahub(
    request: Request,
    ctx: TenantUserContext = Depends(_ADMIN_OP_ROLE),  # noqa: B008
    _2fa: TenantUserContext = Depends(require_admin_totp),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台安全导入 DataHub 元数据（谱系/黑天鹅回放，禁止注入合成模拟 K 线或静态全景指标）。"""
    summary = await seed_datahub(
        session,
        settings=get_api_settings(request),
        include_synthetic_samples=False,
    )
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="admin.datahub.seed",
            resource_type="datahub",
            resource_id=str(summary.get("dataset_version", "ds_v2")),
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json=summary,
        )
    )
    await session.flush()
    return success_response(summary)


@admin_datahub_router.post("/cold-archive", response_model=ApiResponse[dict[str, Any]])
async def admin_run_cold_archive(
    body: ColdArchiveRequest,
    request: Request,
    ctx: TenantUserContext = Depends(_ADMIN_OP_ROLE),  # noqa: B008
    _2fa: TenantUserContext = Depends(require_admin_totp),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台手动/定时触发 30 天以上冷数据转存 Parquet 归档。"""
    cfg = get_api_settings(request)
    archiver = ParquetColdArchiver(
        local_dir=cfg.datahub_parquet_local_dir,
        s3_bucket=cfg.datahub_s3_bucket,
        s3_endpoint=cfg.datahub_s3_endpoint,
    )
    res = await archiver.archive_older_than_days(
        session, cutoff_days=body.cutoff_days, exchange=body.exchange
    )
    payload = {
        "archived_rows": res.archived_rows,
        "file_path": res.file_path,
        "storage_backend": res.storage_backend,
        "parquet_engine": res.parquet_engine,
        "sha256_checksum": res.sha256_checksum,
        "cutoff_days": res.cutoff_days,
    }
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="admin.datahub.cold_archive",
            resource_type="datahub",
            resource_id=res.file_path or "none",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json=payload,
        )
    )
    await session.flush()
    return success_response(payload)


@admin_datahub_router.get("/quality", response_model=ApiResponse[dict[str, Any]])
async def admin_get_datahub_quality(
    _ctx: TenantUserContext = Depends(_ADMIN_READ_ROLE),  # noqa: B008
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """后台 DataHub 数据质量、采集器健康度与数据集版本监控面板。"""
    collectors = (
        await session.scalars(
            select(DataCollectorHealth).order_by(DataCollectorHealth.collector_name.asc())
        )
    ).all()
    datasets = (
        await session.scalars(
            select(DatahubDatasetVersion).order_by(DatahubDatasetVersion.created_at.desc())
        )
    ).all()
    dq_events = (
        await session.scalars(
            select(DataQualityEvent).order_by(DataQualityEvent.detected_at.desc()).limit(50)
        )
    ).all()
    return success_response(
        {
            "collectors": [
                {
                    "collector_name": c.collector_name,
                    "category": c.category,
                    "status": c.status,
                    "requires_key": c.requires_key,
                    "has_key": c.has_key,
                    "circuit_open": c.circuit_open,
                    "records_ingested": c.records_ingested,
                    "last_error": c.last_error,
                }
                for c in collectors
            ],
            "datasets": [
                {
                    "dataset_version": d.dataset_version,
                    "includes_delisted": d.includes_delisted,
                    "symbols_count": d.symbols_count,
                    "bars_count": d.bars_count,
                    "black_swan_packs": list(d.black_swan_packs_json or []),
                    "checksum": d.checksum,
                }
                for d in datasets
            ],
            "quality_events": [
                {
                    "exchange": e.exchange,
                    "symbol": e.symbol,
                    "timeframe": e.timeframe,
                    "event_type": e.event_type,
                    "records_affected": e.records_affected,
                    "detected_at": e.detected_at.isoformat(),
                    "details": dict(e.details_json or {}),
                }
                for e in dq_events
        ],
    }
)


@datahub_router.get("/news", response_model=ApiResponse[dict[str, Any]])
async def get_deduped_turbulence_news(
    request: Request,
    limit: int = Query(default=25, ge=1, le=50),
) -> ApiResponse[dict[str, Any]]:
    """查询全网去重后的加密/美股/宏观动荡新闻（Finnhub/AlphaVantage/Polygon/RSS）与机器人风控系数。"""
    import json

    from alphalynx_engine.datahub.news_feed import MarketNewsAggregator

    kv = getattr(request.app.state, "kv_store", None)
    redis_cli = getattr(request.app.state, "redis_client", None)
    cached_raw: Any = None
    if redis_cli is not None:
        cached_raw = await redis_cli.get("datahub:news:latest")
    elif kv is not None:
        cached_raw = await kv.get("datahub:news:latest")

    if cached_raw:
        try:
            payload = json.loads(
                cached_raw.decode() if isinstance(cached_raw, bytes) else str(cached_raw)
            )
            if isinstance(payload, dict) and len(payload.get("items") or []) > 0:
                payload = {**payload, "items": list(payload["items"])[:limit]}
                return success_response(payload)
        except Exception:
            pass

    snap = await MarketNewsAggregator.from_settings(get_api_settings(request)).collect_snapshot(
        max_items=max(limit, 25)
    )
    data = snap.to_dict()
    if redis_cli is not None and snap.total_deduped > 0:
        await redis_cli.set(
            "datahub:news:latest",
            json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            ex=1800,
        )
    return success_response({**data, "items": list(data.get("items") or [])[:limit]})


@admin_datahub_router.post("/news/refresh", response_model=ApiResponse[dict[str, Any]])
async def admin_refresh_turbulence_news(
    request: Request,
    ctx: TenantUserContext = Depends(_ADMIN_OP_ROLE),  # noqa: B008
    _2fa: TenantUserContext = Depends(require_admin_totp),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """管理端手动触发全球加密/美股/宏观动荡新闻立即采集与去重刷新。"""
    import json

    from alphalynx_engine.datahub.news_feed import MarketNewsAggregator

    snap = await MarketNewsAggregator.from_settings(get_api_settings(request)).collect_snapshot(
        max_items=30
    )
    data = snap.to_dict()
    redis_cli = getattr(request.app.state, "redis_client", None)
    if redis_cli is not None:
        await redis_cli.set(
            "datahub:news:latest",
            json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            ex=1800,
        )
    session.add(
        AuditLog(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            actor_role=ctx.primary_role,
            action="admin.datahub.news_refresh",
            resource_type="datahub_news",
            resource_id="latest",
            ip_address=get_client_ip(request),
            trace_id=getattr(request.state, "trace_id", None),
            details_json={
                "total_deduped": snap.total_deduped,
                "turbulence_regime": snap.turbulence_regime,
            },
        )
    )
    await session.flush()
    return success_response(data)
