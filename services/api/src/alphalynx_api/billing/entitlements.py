"""套餐配置与权益校验中间件（创建机器人、调用 AI、发起回测前统一拦截超额请求）。"""

from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import AiCallRecord, BacktestJob, Bot, Plan, Tenant
from alphalynx_shared.enums import AccountEnvironment, BacktestStatus, BotStatus, MarketType
from alphalynx_shared.exceptions import QuotaExceededError
from alphalynx_shared.types import utc_now
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_PLANS: tuple[dict[str, Any], ...] = (
    {
        "code": "free",
        "name": "Free 体验版",
        "monthly_price_usdt": Decimal("0"),
        "annual_price_usdt": Decimal("0"),
        "billing_cycle_days": 30,
        "max_active_bots": 2,
        "daily_ai_quota": 10,
        "allowed_strategy_categories": [
            "grid",
            "dca",
            "trend",
            "mean_reversion",
            "momentum",
            "rebalance",
            "signal",
        ],
        "max_backtest_days": 30,
        "backtest_concurrency": 1,
        "allow_live_trading": False,
        "allow_options": False,
        "allow_arbitrage": False,
        "is_active": True,
        "sort_order": 1,
    },
    {
        "code": "pro",
        "name": "Pro 专业版",
        "monthly_price_usdt": Decimal("49"),
        "annual_price_usdt": Decimal("468"),
        "billing_cycle_days": 30,
        "max_active_bots": 15,
        "daily_ai_quota": 120,
        "allowed_strategy_categories": [
            "grid",
            "dca",
            "trend",
            "mean_reversion",
            "momentum",
            "rebalance",
            "signal",
            "arbitrage",
        ],
        "max_backtest_days": 365,
        "backtest_concurrency": 3,
        "allow_live_trading": True,
        "allow_options": False,
        "allow_arbitrage": True,
        "is_active": True,
        "sort_order": 2,
    },
    {
        "code": "elite",
        "name": "Elite 旗舰版",
        "monthly_price_usdt": Decimal("149"),
        "annual_price_usdt": Decimal("1428"),
        "billing_cycle_days": 30,
        "max_active_bots": 50,
        "daily_ai_quota": 600,
        "allowed_strategy_categories": [
            "grid",
            "dca",
            "trend",
            "mean_reversion",
            "momentum",
            "rebalance",
            "signal",
            "arbitrage",
            "options",
            "market_making",
            "ai",
        ],
        "max_backtest_days": 730,
        "backtest_concurrency": 6,
        "allow_live_trading": True,
        "allow_options": True,
        "allow_arbitrage": True,
        "is_active": True,
        "sort_order": 3,
    },
    {
        "code": "team",
        "name": "Team 机构协作版",
        "monthly_price_usdt": Decimal("399"),
        "annual_price_usdt": Decimal("3828"),
        "billing_cycle_days": 30,
        "max_active_bots": 500,
        "daily_ai_quota": 5000,
        "allowed_strategy_categories": ["*"],
        "max_backtest_days": 1460,
        "backtest_concurrency": 20,
        "allow_live_trading": True,
        "allow_options": True,
        "allow_arbitrage": True,
        "is_active": True,
        "sort_order": 4,
    },
)


def _infer_strategy_category(strategy_code: str) -> str:
    code = strategy_code.lower()
    if "grid" in code:
        return "grid"
    if "dca" in code:
        return "dca"
    if "arb" in code or "basis" in code:
        return "arbitrage"
    if any(k in code for k in ("covered_call", "put", "strangle", "option")):
        return "options"
    if "market_making" in code:
        return "market_making"
    if "ai_" in code:
        return "ai"
    if "rebalance" in code:
        return "rebalance"
    if "mean_reversion" in code:
        return "mean_reversion"
    if "momentum" in code:
        return "momentum"
    if "tv_signal" in code:
        return "signal"
    return "trend"


async def ensure_default_plans_seeded(session: AsyncSession) -> list[Plan]:
    """幂等初始化 Free / Pro / Elite / Team 四个默认套餐配置。"""
    existing = {p.code: p for p in (await session.scalars(select(Plan))).all()}
    for item in DEFAULT_PLANS:
        code = str(item["code"])
        if code in existing:
            continue
        plan = Plan(
            code=code,
            name=str(item["name"]),
            monthly_price_usdt=item["monthly_price_usdt"],
            annual_price_usdt=item["annual_price_usdt"],
            billing_cycle_days=int(item["billing_cycle_days"]),
            max_active_bots=int(item["max_active_bots"]),
            daily_ai_quota=int(item["daily_ai_quota"]),
            allowed_strategy_categories=list(item["allowed_strategy_categories"]),
            max_backtest_days=int(item["max_backtest_days"]),
            backtest_concurrency=int(item["backtest_concurrency"]),
            allow_live_trading=bool(item["allow_live_trading"]),
            allow_options=bool(item["allow_options"]),
            allow_arbitrage=bool(item["allow_arbitrage"]),
            is_active=bool(item["is_active"]),
            sort_order=int(item["sort_order"]),
        )
        session.add(plan)
        existing[code] = plan
    await session.flush()
    return sorted(existing.values(), key=lambda p: p.sort_order)


async def get_tenant_plan(session: AsyncSession, tenant_id: object) -> Plan:
    """获取租户当前生效的套餐实体配置。"""
    await ensure_default_plans_seeded(session)
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id))
    tier_code = (tenant.plan_tier if tenant is not None else "free").strip().lower()
    plan = await session.scalar(select(Plan).where(Plan.code == tier_code))
    if plan is not None:
        return plan
    fallback = await session.scalar(select(Plan).where(Plan.code == "free"))
    assert fallback is not None
    return fallback


async def check_bot_creation_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
    user_id: object,
    environment: str,
    market_type: str,
    strategy_code: str,
) -> Plan:
    """创建或升级机器人前校验：活跃数量配额、是否允许实盘、期权、套利与策略分类权限。"""
    plan = await get_tenant_plan(session, tenant_id)
    if environment == AccountEnvironment.LIVE.value and not plan.allow_live_trading:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 仅支持模拟盘体验，请升级至 Pro 及以上开启实盘"
        )

    if market_type == MarketType.OPTION.value and not plan.allow_options:
        raise QuotaExceededError(f"当前套餐 [{plan.code}] 未解锁期权交易权限，请升级至 Elite")

    category = _infer_strategy_category(strategy_code)
    if category == "arbitrage" and not plan.allow_arbitrage:
        raise QuotaExceededError(f"当前套餐 [{plan.code}] 未解锁套利策略权限，请升级至 Pro 及以上")

    allowed_cats = set(plan.allowed_strategy_categories or [])
    if "*" not in allowed_cats and allowed_cats and category not in allowed_cats:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 不允许运行 [{category}] 类策略（{strategy_code}）"
        )

    active_bots = int(
        (
            await session.scalar(
                select(func.count(Bot.id)).where(
                    Bot.user_id == user_id,
                    Bot.status != BotStatus.STOPPED.value,
                )
            )
        )
        or 0
    )
    if active_bots >= plan.max_active_bots:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 最多允许 {plan.max_active_bots} 个非停止机器人，已达上限"
        )
    return plan


async def check_ai_call_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
    user_id: object,
) -> Plan:
    """AI 调用前校验当日 UTC 配额上限（与 AI 编排器一致按 UTC 零点窗口与非缓存成功调用计次）。"""
    plan = await get_tenant_plan(session, tenant_id)
    now_dt = utc_now()
    day_start = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    used_today = int(
        (
            await session.scalar(
                select(func.count(AiCallRecord.id)).where(
                    AiCallRecord.user_id == user_id,
                    AiCallRecord.cache_hit.is_(False),
                    AiCallRecord.status == "success",
                    AiCallRecord.called_at >= day_start,
                )
            )
        )
        or 0
    )
    if used_today >= plan.daily_ai_quota:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 今日 AI 调用配额 ({plan.daily_ai_quota}) 已用尽"
        )
    return plan


async def check_backtest_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
    user_id: object,
    lookback_days: int,
) -> Plan:
    """回测前校验并发数与历史回测天数限制。"""
    plan = await get_tenant_plan(session, tenant_id)
    if lookback_days > plan.max_backtest_days:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 最长支持 {plan.max_backtest_days} 天历史回测"
            f"（请求 {lookback_days} 天）"
        )
    active_jobs = int(
        (
            await session.scalar(
                select(func.count(BacktestJob.id)).where(
                    BacktestJob.user_id == user_id,
                    BacktestJob.status.in_(
                        [BacktestStatus.QUEUED.value, BacktestStatus.RUNNING.value]
                    ),
                )
            )
        )
        or 0
    )
    if active_jobs >= plan.backtest_concurrency:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 最大并发回测任务数为 {plan.backtest_concurrency}"
        )
    return plan


async def check_datahub_dataset_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
) -> Plan:
    """DataHub 2.0 清洗历史数据集查询权益校验：仅 Elite / Team 套餐开放历史数据集导出。"""
    plan = await get_tenant_plan(session, tenant_id)
    if plan.code not in ("elite", "team"):
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 暂不支持清洗历史数据集接口，请升级至 Elite 或 Team 版"
        )
    return plan


# Free / Pro / Elite / Team 扩展功能配额矩阵
PLAN_FEATURE_MATRIX: dict[str, dict[str, Any]] = {
    "free": {
        "allowed_earn_schemes": (
            "l0_fixed_yield",
            "l05_stable_carry",
            "l1_earn_grid",
        ),
        "daily_replay_limit": 3,
        "allow_stress_test": False,
        "allow_smart_routing": False,
        "allow_quant_researcher": False,
        "allow_multi_model_cv": False,
        "allow_subaccount_transfer": False,
        "allow_whitelabel": False,
        "allow_delayed_radar_only": True,
    },
    "pro": {
        "allowed_earn_schemes": ("*",),
        "daily_replay_limit": 30,
        "allow_stress_test": True,
        "allow_smart_routing": False,
        "allow_quant_researcher": False,
        "allow_multi_model_cv": False,
        "allow_subaccount_transfer": False,
        "allow_whitelabel": False,
        "allow_delayed_radar_only": False,
    },
    "elite": {
        "allowed_earn_schemes": ("*",),
        "daily_replay_limit": 200,
        "allow_stress_test": True,
        "allow_smart_routing": True,
        "allow_quant_researcher": True,
        "allow_multi_model_cv": True,
        "allow_subaccount_transfer": False,
        "allow_whitelabel": False,
        "allow_delayed_radar_only": False,
    },
    "team": {
        "allowed_earn_schemes": ("*",),
        "daily_replay_limit": 1000,
        "allow_stress_test": True,
        "allow_smart_routing": True,
        "allow_quant_researcher": True,
        "allow_multi_model_cv": True,
        "allow_subaccount_transfer": True,
        "allow_whitelabel": True,
        "allow_delayed_radar_only": False,
    },
}


def get_plan_feature_snapshot(plan_code: str) -> dict[str, Any]:
    """返回指定套餐代码对应的 功能解锁清单。"""
    normalized = plan_code.strip().lower()
    return dict(PLAN_FEATURE_MATRIX.get(normalized, PLAN_FEATURE_MATRIX["free"]))


async def check_vault_scheme_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
    scheme_code: str,
    isolation_mode: str = "platform_quota",
) -> Plan:
    """校验资金仓方案等级与子账户划转权限（Free 仅 L0/L0.5/L1；Team 开放多子账户划转）。"""
    plan = await get_tenant_plan(session, tenant_id)
    feats = get_plan_feature_snapshot(plan.code)
    allowed = tuple(feats["allowed_earn_schemes"])
    if "*" not in allowed and scheme_code not in allowed:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 仅支持 L0/L0.5/L1 基础生息方案，"
            f"方案 [{scheme_code}] 请升级至 Pro 及以上版本"
        )
    if isolation_mode == "exchange_subaccount" and not bool(feats["allow_subaccount_transfer"]):
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 仅支持额度隔离模式；交易所多子账户直连划转仅向 Team 版开放"
        )
    return plan


async def check_stress_test_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
) -> Plan:
    """黑天鹅极端压力测试需 Pro 及以上套餐解锁。"""
    plan = await get_tenant_plan(session, tenant_id)
    feats = get_plan_feature_snapshot(plan.code)
    if not bool(feats["allow_stress_test"]):
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 暂未解锁黑天鹅压力测试，请升级至 Pro 及以上版本"
        )
    return plan


async def check_replay_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
    today_count: int,
) -> Plan:
    """行情回放练兵场每日创建次数限额校验（Free 每日限 3 次）。"""
    plan = await get_tenant_plan(session, tenant_id)
    feats = get_plan_feature_snapshot(plan.code)
    limit = int(feats["daily_replay_limit"])
    if today_count >= limit:
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 今日行情回放练兵场次数已达上限 ({limit} 次/日)"
        )
    return plan


async def check_smart_routing_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
) -> Plan:
    """智能订单路由（SOR）仅限 Elite / Team 套餐。"""
    plan = await get_tenant_plan(session, tenant_id)
    feats = get_plan_feature_snapshot(plan.code)
    if not bool(feats["allow_smart_routing"]):
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 暂未解锁跨所智能订单路由（SOR），请升级至 Elite 或 Team 版"
        )
    return plan


async def check_cross_validation_entitlement(
    session: AsyncSession,
    *,
    tenant_id: object,
) -> Plan:
    """多模型交叉验证仅限 Elite / Team 套餐。"""
    plan = await get_tenant_plan(session, tenant_id)
    feats = get_plan_feature_snapshot(plan.code)
    if not bool(feats["allow_multi_model_cv"]):
        raise QuotaExceededError(
            f"当前套餐 [{plan.code}] 暂未解锁多模型交叉验证，请升级至 Elite 或 Team 版"
        )
    return plan
