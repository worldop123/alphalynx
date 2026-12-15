"""AI 进阶应用套件、开放 API (HMAC + 作用域) 与交易日记/税务报表导出路由。"""

import csv
import hashlib
import hmac
import io
import secrets
import time
import uuid
from datetime import datetime
from typing import Any, Literal

from alphalynx_engine.ai.suite import (
    AiBriefingGenerator,
    AiRiskCheckupEngine,
    AiTradingCoach,
    ManualTradeSample,
    PositionRiskInput,
    VisualBlockCompiler,
)
from alphalynx_shared.crypto.envelope import (
    EncryptedAccountSecrets,
    EncryptedFieldBlob,
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
)
from alphalynx_shared.db.base import set_rls_context
from alphalynx_shared.db.models import (
    AiBriefing,
    Bot,
    BotFill,
    ExchangeAccount,
    PlatformApiKey,
    RadarOpportunity,
    TradeJournalEntry,
    VisualStrategyBlueprint,
)
from alphalynx_shared.enums import RoleCode
from alphalynx_shared.exceptions import (
    AuthenticationError,
    AuthorizationError,
    NotFoundError,
    RateLimitError,
)
from alphalynx_shared.schemas import ApiResponse, success_response
from alphalynx_shared.types import ZERO, to_decimal, utc_now
from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from openpyxl import Workbook  # type: ignore[import-untyped]
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from alphalynx_api.auth import (
    TenantUserContext,
    get_current_user,
    get_envelope_cipher,
    get_public_db_session,
    get_rls_session,
)
from alphalynx_api.rate_limit import get_rate_limiter_backend

ai_suite_router = APIRouter(prefix="/api/v1/ai/suite", tags=["ai-suite"])
developer_router = APIRouter(prefix="/api/v1/developer/keys", tags=["developer-keys"])
open_api_router = APIRouter(prefix="/api/open/v1", tags=["open-api"])
journal_reports_router = APIRouter(prefix="/api/v1", tags=["journal-and-reports"])


# --- 1. AI 进阶应用：早晚报、30 日交易教练、账户风险体检、可视化积木编译器 ---


class GenerateBriefingRequest(BaseModel):
    period: Literal["morning", "evening"] = "morning"
    market_regime: str = "trend_up"
    btc_price: str = "95000"
    btc_24h_pct: str = "2.1"
    equity_usdt: str = "10000"
    daily_pnl_usdt: str = "150"


@ai_suite_router.post("/briefings/generate", response_model=ApiResponse[dict[str, Any]])
async def generate_ai_briefing(
    body: GenerateBriefingRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    opps = (
        await session.scalars(
            select(RadarOpportunity)
            .where(RadarOpportunity.tenant_id == ctx.tenant_id)
            .order_by(RadarOpportunity.score.desc())
            .limit(5)
        )
    ).all()
    active_bots = (
        await session.scalars(
            select(Bot).where(Bot.user_id == ctx.user_id, Bot.status.in_(["running", "paper"]))
        )
    ).all()
    digest = AiBriefingGenerator.generate(
        period=body.period,
        market_regime=body.market_regime,
        btc_price=to_decimal(body.btc_price),
        btc_24h_pct=to_decimal(body.btc_24h_pct),
        radar_top=[
            {
                "symbol": o.symbol,
                "opportunity_type": o.opportunity_type,
                "score": str(o.score),
                "ai_summary": o.ai_summary,
            }
            for o in opps
        ],
        equity_usdt=to_decimal(body.equity_usdt),
        daily_pnl_usdt=to_decimal(body.daily_pnl_usdt),
        active_bots=len(active_bots),
    )
    row = AiBriefing(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        period=digest.period,
        summary_md=digest.summary_md,
        radar_highlights_json=digest.radar_highlights,
        personal_perf_json=digest.personal_perf,
        delivered_channels_json=digest.channels,
    )
    session.add(row)
    await session.flush()
    return success_response(
        {
            "id": str(row.id),
            "period": row.period,
            "summary_md": row.summary_md,
            "radar_highlights": row.radar_highlights_json,
            "personal_perf": row.personal_perf_json,
            "delivered_channels": row.delivered_channels_json,
            "generated_at": row.generated_at.isoformat(),
        }
    )


@ai_suite_router.get("/briefings", response_model=ApiResponse[list[dict[str, Any]]])
async def list_ai_briefings(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(AiBriefing)
            .where(AiBriefing.user_id == ctx.user_id)
            .order_by(AiBriefing.generated_at.desc())
            .limit(30)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "period": r.period,
                "summary_md": r.summary_md,
                "delivered_channels": r.delivered_channels_json,
                "generated_at": r.generated_at.isoformat(),
            }
            for r in rows
        ]
    )


class CoachSampleItem(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    notional_usdt: str
    realized_pnl_usdt: str
    price_change_1h_pct: str = "0"
    hold_minutes: int = 60
    executed_at: datetime | None = None


class CoachAnalyzeRequest(BaseModel):
    account_equity_usdt: str = "10000"
    samples: list[CoachSampleItem] = Field(default_factory=list)


@ai_suite_router.post("/coach/analyze", response_model=ApiResponse[dict[str, Any]])
async def run_ai_trading_coach(
    body: CoachAnalyzeRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    now = utc_now()
    samples = [
        ManualTradeSample(
            symbol=s.symbol,
            side=s.side,
            notional_usdt=to_decimal(s.notional_usdt),
            realized_pnl_usdt=to_decimal(s.realized_pnl_usdt),
            price_change_1h_pct=to_decimal(s.price_change_1h_pct),
            hold_minutes=s.hold_minutes,
            executed_at=s.executed_at or now,
        )
        for s in body.samples
    ]
    if not samples:
        db_fills = (
            await session.scalars(
                select(BotFill)
                .where(BotFill.user_id == ctx.user_id)
                .order_by(BotFill.executed_at.desc())
                .limit(200)
            )
        ).all()
        samples = [
            ManualTradeSample(
                symbol=f.symbol,
                side=f.side,
                notional_usdt=f.price * f.amount,
                realized_pnl_usdt=f.realized_pnl,
                price_change_1h_pct=ZERO,
                hold_minutes=120,
                executed_at=f.executed_at,
            )
            for f in db_fills
        ]
    report = AiTradingCoach.analyze_30d(
        samples, account_equity_usdt=to_decimal(body.account_equity_usdt), now=now
    )
    return success_response(
        {
            "score": report.score,
            "total_manual_trades": report.total_manual_trades,
            "detected_biases": report.detected_biases,
            "recommendations": report.recommendations,
        }
    )


class RiskCheckupPositionItem(BaseModel):
    symbol: str
    notional_usdt: str
    leverage: str = "1"
    liquidation_distance_pct: str | None = None
    direction: Literal["long", "short"] = "long"


class RiskCheckupRequest(BaseModel):
    equity_usdt: str = "10000"
    positions: list[RiskCheckupPositionItem] = Field(default_factory=list)


@ai_suite_router.post("/risk-checkup", response_model=ApiResponse[dict[str, Any]])
async def run_ai_risk_checkup(
    body: RiskCheckupRequest,
    _ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    report = AiRiskCheckupEngine.inspect(
        equity_usdt=to_decimal(body.equity_usdt),
        positions=[
            PositionRiskInput(
                symbol=p.symbol,
                notional_usdt=to_decimal(p.notional_usdt),
                leverage=to_decimal(p.leverage),
                liquidation_distance_pct=(
                    to_decimal(p.liquidation_distance_pct)
                    if p.liquidation_distance_pct is not None
                    else None
                ),
                direction=p.direction,
            )
            for p in body.positions
        ],
    )
    return success_response(
        {
            "risk_score": report.risk_score,
            "risk_level": report.risk_level,
            "effective_leverage": format(report.effective_leverage, "f"),
            "top_concentration_pct": format(report.top_concentration_pct, "f"),
            "directional_skew_pct": format(report.directional_skew_pct, "f"),
            "min_liq_distance_pct": (
                format(report.min_liq_distance_pct, "f")
                if report.min_liq_distance_pct is not None
                else None
            ),
            "findings": report.findings,
            "recommendations": report.recommendations,
        }
    )


class NlToBlocksRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=500)


@ai_suite_router.post("/blocks/from-nl", response_model=ApiResponse[dict[str, Any]])
async def nl_to_visual_blocks(
    body: NlToBlocksRequest,
    _ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    blocks = VisualBlockCompiler.natural_language_to_blocks(body.prompt)
    compiled = VisualBlockCompiler.compile_blocks(blocks)
    return success_response({"blocks": blocks, "compiled_config": compiled})


class CompileBlocksRequest(BaseModel):
    name: str = Field(default="可视化积木策略", max_length=120)
    description: str = ""
    blocks: dict[str, Any]
    save: bool = True


@ai_suite_router.post("/blocks/compile", response_model=ApiResponse[dict[str, Any]])
async def compile_and_save_visual_blocks(
    body: CompileBlocksRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    compiled = VisualBlockCompiler.compile_blocks(body.blocks)
    blueprint_id: str | None = None
    if body.save:
        bp = VisualStrategyBlueprint(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            name=body.name.strip(),
            description=body.description.strip(),
            blocks_json=body.blocks,
            compiled_config_json=compiled,
        )
        session.add(bp)
        await session.flush()
        blueprint_id = str(bp.id)
    return success_response({"blueprint_id": blueprint_id, "compiled_config": compiled})


# --- 2. 开放 API (Scoped Platform API Keys + HMAC 验签 + 独立限流) ---


class CreatePlatformApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    scopes: list[Literal["readonly", "bot_control", "radar_data"]] = Field(
        default_factory=lambda: list[Literal["readonly", "bot_control", "radar_data"]](["readonly"])
    )
    rate_limit_per_min: int = Field(default=120, ge=10, le=3000)


@developer_router.post(
    "", response_model=ApiResponse[dict[str, Any]], status_code=status.HTTP_201_CREATED
)
async def create_platform_api_key(
    body: CreatePlatformApiKeyRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
    cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    """生成平台级 API Key（支持 readonly/bot_control/radar_data 作用域与限流，密钥仅展示一次）。"""
    key_id = f"alx_{secrets.token_hex(10)}"
    raw_secret = f"alx_sec_{secrets.token_hex(24)}"
    rec_id = uuid.uuid4()
    aad = build_credential_aad(
        tenant_id=str(ctx.tenant_id),
        user_id=str(ctx.user_id),
        credential_id=str(rec_id),
    )
    enc = await cipher.encrypt_account_fields(
        ExchangeSecretPayload(api_key=key_id, api_secret=raw_secret),
        aad=aad,
    )
    row = PlatformApiKey(
        id=rec_id,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        name=body.name.strip(),
        key_id=key_id,
        secret_envelope_json={
            "key_id": enc.key_id,
            "dek_nonce_b64": enc.dek_nonce_b64,
            "encrypted_dek_b64": enc.encrypted_dek_b64,
            "encrypted_key": {
                "nonce_b64": enc.encrypted_key.nonce_b64,
                "ciphertext_b64": enc.encrypted_key.ciphertext_b64,
            },
            "encrypted_secret": {
                "nonce_b64": enc.encrypted_secret.nonce_b64,
                "ciphertext_b64": enc.encrypted_secret.ciphertext_b64,
            },
        },
        scopes_json=sorted(set(body.scopes)),
        rate_limit_per_min=body.rate_limit_per_min,
        status="active",
    )
    session.add(row)
    await session.flush()
    return success_response(
        {
            "id": str(row.id),
            "name": row.name,
            "key_id": row.key_id,
            "api_secret": raw_secret,
            "scopes": row.scopes_json,
            "rate_limit_per_min": row.rate_limit_per_min,
        }
    )


@developer_router.get("", response_model=ApiResponse[list[dict[str, Any]]])
async def list_platform_api_keys(
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(PlatformApiKey)
            .where(PlatformApiKey.user_id == ctx.user_id)
            .order_by(PlatformApiKey.created_at.desc())
        )
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "name": r.name,
                "key_id": r.key_id,
                "scopes": r.scopes_json,
                "rate_limit_per_min": r.rate_limit_per_min,
                "status": r.status,
                "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None,
            }
            for r in rows
        ]
    )


def require_open_api_scope(required_scope: str) -> Any:
    async def _dep(
        request: Request,
        x_alx_key: str | None = Header(default=None),
        x_alx_ts: str | None = Header(default=None),
        x_alx_sign: str | None = Header(default=None),
        session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
        cipher: EnvelopeCipher = Depends(get_envelope_cipher),  # noqa: B008
    ) -> PlatformApiKey:
        if not (x_alx_key and x_alx_ts and x_alx_sign):
            raise AuthenticationError("缺少 Open API HMAC 鉴权请求头 (X-ALX-KEY/TS/SIGN)")
        try:
            ts_int = int(x_alx_ts)
        except ValueError as exc:
            raise AuthenticationError("X-ALX-TS 时间戳非法") from exc
        if abs(int(time.time()) - ts_int) > 300:
            raise AuthenticationError("Open API 请求时间戳已过期（重放窗口 ±300s）")

        await set_rls_context(
            session,
            tenant_id=uuid.UUID(int=0),
            user_id=uuid.UUID(int=0),
            role=RoleCode.SUPER_ADMIN.value,
        )
        key_row = await session.scalar(
            select(PlatformApiKey).where(
                PlatformApiKey.key_id == x_alx_key.strip(),
                PlatformApiKey.status == "active",
            )
        )
        if key_row is None:
            raise AuthenticationError("Open API Key 无效或已停用")
        if required_scope not in (key_row.scopes_json or []):
            raise AuthorizationError(f"当前 API Key 缺少作用域权限: {required_scope}")

        limiter = get_rate_limiter_backend(request)
        allowed, _rem = await limiter.check_and_record(
            f"open_api:{key_row.key_id}",
            limit=key_row.rate_limit_per_min,
            window_seconds=60,
        )
        if not allowed:
            raise RateLimitError("Open API Key 请求超出每分钟限流额度")

        env_doc = key_row.secret_envelope_json
        secrets_obj = EncryptedAccountSecrets(
            version=1,
            key_id=str(env_doc["key_id"]),
            dek_nonce_b64=str(env_doc["dek_nonce_b64"]),
            encrypted_dek_b64=str(env_doc["encrypted_dek_b64"]),
            encrypted_key=EncryptedFieldBlob(
                nonce_b64=str(env_doc["encrypted_key"]["nonce_b64"]),
                ciphertext_b64=str(env_doc["encrypted_key"]["ciphertext_b64"]),
            ),
            encrypted_secret=EncryptedFieldBlob(
                nonce_b64=str(env_doc["encrypted_secret"]["nonce_b64"]),
                ciphertext_b64=str(env_doc["encrypted_secret"]["ciphertext_b64"]),
            ),
        )
        aad = build_credential_aad(
            tenant_id=str(key_row.tenant_id),
            user_id=str(key_row.user_id),
            credential_id=str(key_row.id),
        )
        decrypted = await cipher.decrypt_account_fields(secrets_obj, aad=aad)
        raw_body = (await request.body()).decode("utf-8")
        signing_str = f"{x_alx_ts}:{request.method.upper()}:{request.url.path}:{raw_body}"
        expected = hmac.new(
            decrypted.api_secret.encode("utf-8"),
            signing_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, x_alx_sign.strip().lower()):
            raise AuthenticationError("Open API HMAC 签名校验失败")

        await set_rls_context(
            session,
            tenant_id=key_row.tenant_id,
            user_id=key_row.user_id,
            role=RoleCode.USER.value,
        )
        key_row.last_used_at = utc_now()
        await session.flush()
        return key_row

    return _dep


@open_api_router.get("/account/summary", response_model=ApiResponse[dict[str, Any]])
async def open_api_account_summary(
    key_row: PlatformApiKey = Depends(require_open_api_scope("readonly")),  # noqa: B008
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    accounts = (
        await session.scalars(
            select(ExchangeAccount).where(ExchangeAccount.user_id == key_row.user_id)
        )
    ).all()
    bots = (await session.scalars(select(Bot).where(Bot.user_id == key_row.user_id))).all()
    total_eq = sum((b.current_equity_usdt for b in bots), ZERO)
    return success_response(
        {
            "user_id": str(key_row.user_id),
            "exchange_accounts_count": len(accounts),
            "bots_count": len(bots),
            "total_bot_equity_usdt": format(total_eq, "f"),
        }
    )


@open_api_router.get("/radar/opportunities", response_model=ApiResponse[list[dict[str, Any]]])
async def open_api_radar_opportunities(
    key_row: PlatformApiKey = Depends(require_open_api_scope("radar_data")),  # noqa: B008
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        await session.scalars(
            select(RadarOpportunity)
            .where(RadarOpportunity.tenant_id == key_row.tenant_id)
            .order_by(RadarOpportunity.score.desc())
            .limit(30)
        )
    ).all()
    return success_response(
        [
            {
                "id": str(o.id),
                "exchange": o.exchange,
                "symbol": o.symbol,
                "opportunity_type": o.opportunity_type,
                "score": format(o.score, "f"),
                "ai_summary": o.ai_summary,
            }
            for o in rows
        ]
    )


@open_api_router.post("/bots/{bot_id}/control", response_model=ApiResponse[dict[str, Any]])
async def open_api_control_bot(
    bot_id: uuid.UUID,
    action: Literal["pause", "stop"] = Query(default="pause"),
    key_row: PlatformApiKey = Depends(require_open_api_scope("bot_control")),  # noqa: B008
    session: AsyncSession = Depends(get_public_db_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    bot = await session.scalar(select(Bot).where(Bot.id == bot_id, Bot.user_id == key_row.user_id))
    if bot is None:
        raise NotFoundError("机器人不存在")
    bot.status = "paused" if action == "pause" else "stopped"
    await session.flush()
    return success_response({"bot_id": str(bot.id), "status": bot.status})


# --- 3. 交易日记与 CSV / Excel 报税对账报表导出 ---


class CreateJournalEntryRequest(BaseModel):
    fill_ref_id: str = Field(min_length=1, max_length=120)
    exchange: str = "okx"
    symbol: str
    side: Literal["buy", "sell"] = "buy"
    strategy_code: str | None = None
    notes: str = ""
    tags: list[str] = Field(default_factory=list)
    screenshot_url: str | None = None


@journal_reports_router.post(
    "/journal/entries",
    response_model=ApiResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
)
async def create_journal_entry(
    body: CreateJournalEntryRequest,
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[dict[str, Any]]:
    entry = TradeJournalEntry(
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        fill_ref_id=body.fill_ref_id.strip(),
        exchange=body.exchange.strip().lower(),
        symbol=body.symbol.strip(),
        side=body.side,
        strategy_code=body.strategy_code,
        notes=body.notes.strip(),
        tags_json=body.tags,
        screenshot_url=body.screenshot_url,
    )
    session.add(entry)
    await session.flush()
    return success_response({"id": str(entry.id), "fill_ref_id": entry.fill_ref_id})


@journal_reports_router.get("/journal/entries", response_model=ApiResponse[list[dict[str, Any]]])
async def list_journal_entries(
    exchange: str | None = Query(default=None),
    strategy_code: str | None = Query(default=None),
    symbol: str | None = Query(default=None),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> ApiResponse[list[dict[str, Any]]]:
    stmt = select(TradeJournalEntry).where(TradeJournalEntry.user_id == ctx.user_id)
    if exchange:
        stmt = stmt.where(TradeJournalEntry.exchange == exchange.strip().lower())
    if strategy_code:
        stmt = stmt.where(TradeJournalEntry.strategy_code == strategy_code.strip())
    if symbol:
        stmt = stmt.where(TradeJournalEntry.symbol == symbol.strip())
    rows = (
        await session.scalars(stmt.order_by(TradeJournalEntry.executed_at.desc()).limit(200))
    ).all()
    return success_response(
        [
            {
                "id": str(r.id),
                "fill_ref_id": r.fill_ref_id,
                "exchange": r.exchange,
                "symbol": r.symbol,
                "side": r.side,
                "strategy_code": r.strategy_code,
                "notes": r.notes,
                "tags": r.tags_json,
                "screenshot_url": r.screenshot_url,
                "executed_at": r.executed_at.isoformat(),
            }
            for r in rows
        ]
    )


@journal_reports_router.get("/reports/export")
async def export_tax_reconciliation_report(
    format_type: Literal["csv", "xlsx"] = Query(default="csv", alias="format"),
    ctx: TenantUserContext = Depends(get_current_user),  # noqa: B008
    session: AsyncSession = Depends(get_rls_session),  # noqa: B008
) -> Response:
    """导出成交记录、资金费、手续费与已实现盈亏汇总报表（支持 CSV 与 Excel .xlsx）。"""
    fills = (
        await session.scalars(
            select(BotFill)
            .where(BotFill.user_id == ctx.user_id)
            .order_by(BotFill.executed_at.desc())
            .limit(2000)
        )
    ).all()
    bots = (await session.scalars(select(Bot).where(Bot.user_id == ctx.user_id))).all()
    total_funding = sum((b.total_funding_usdt for b in bots), ZERO)
    total_fees = sum((f.fee for f in fills), ZERO)
    total_pnl = sum((f.realized_pnl for f in fills), ZERO)

    headers_row = [
        "executed_at_utc",
        "exchange",
        "symbol",
        "side",
        "price",
        "amount",
        "fee",
        "fee_currency",
        "realized_pnl_usdt",
    ]
    data_rows = [
        [
            f.executed_at.isoformat(),
            f.exchange,
            f.symbol,
            f.side,
            format(f.price, "f"),
            format(f.amount, "f"),
            format(f.fee, "f"),
            f.fee_currency,
            format(f.realized_pnl, "f"),
        ]
        for f in fills
    ]

    if format_type == "xlsx":
        wb = Workbook()
        ws_fills = wb.active
        assert ws_fills is not None
        ws_fills.title = "Fills"
        ws_fills.append(headers_row)
        for row in data_rows:
            ws_fills.append(row)

        ws_sum = wb.create_sheet("Summary")
        ws_sum.append(["Metric", "Amount_USDT"])
        ws_sum.append(["Total Fills Count", str(len(fills))])
        ws_sum.append(["Total Trading Fees", format(total_fees, "f")])
        ws_sum.append(["Total Funding Fees", format(total_funding, "f")])
        ws_sum.append(["Total Realized PnL", format(total_pnl, "f")])

        buf = io.BytesIO()
        wb.save(buf)
        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="alphalynx_tax_report.xlsx"'},
        )

    csv_buf = io.StringIO()
    writer = csv.writer(csv_buf)
    writer.writerow(headers_row)
    writer.writerows(data_rows)
    writer.writerow([])
    writer.writerow(["SUMMARY_METRIC", "VALUE"])
    writer.writerow(["Total Trading Fees", format(total_fees, "f")])
    writer.writerow(["Total Funding Fees", format(total_funding, "f")])
    writer.writerow(["Total Realized PnL", format(total_pnl, "f")])

    return Response(
        content=csv_buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="alphalynx_tax_report.csv"'},
    )
