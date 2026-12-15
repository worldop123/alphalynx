"""交易所活期理财 API 集成（L0 固收宝 / L1 生息网格联动）：含权限检测与优雅降级提醒。"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

from alphalynx_shared.enums import AccountEnvironment, ExchangeId, MarketType, OrderSide, OrderType
from alphalynx_shared.exceptions import ValidationError
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import ONE, ZERO, utc_now

from alphalynx_engine.exchanges.binance import BinanceAdapter
from alphalynx_engine.exchanges.bitget import BitgetAdapter
from alphalynx_engine.exchanges.ccxt_adapter import _to_dec_req
from alphalynx_engine.exchanges.okx import OkxAdapter
from alphalynx_engine.risk.models import OrderIntent

logger = get_logger(__name__)

_EARN_SUPPORTED_EXCHANGES = frozenset({"okx", "binance", "bitget"})


@dataclass(frozen=True, slots=True)
class EarnProductInfo:
    """交易所活期理财产品/持仓信息（所有利率/金额均为 Decimal）。"""

    exchange: str
    asset: str
    product_id: str
    apy_pct: Decimal
    invested_amount: Decimal
    pending_redemption: Decimal
    min_purchase: Decimal
    redeemable: bool = True
    estimated_daily_yield: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class EarnOperationResult:
    """活期申购/赎回执行结果（权限不足或不支持交易所时自动降级为 reminder_only）。"""

    exchange: str
    asset: str
    action: str  # subscribe / redeem / inspect
    amount: Decimal
    mode: str  # executed | reminder_only
    success: bool
    message: str
    order_ref: str | None = None
    estimated_annual_yield_usdt: Decimal = ZERO
    timestamp: datetime = field(default_factory=utc_now)


class EarnApiService:
    """统一封装 Binance / OKX / Bitget 活期理财 API，并支持权限缺口降级提醒。"""

    def supports_earn_api(self, exchange: str) -> bool:
        return exchange.lower() in _EARN_SUPPORTED_EXCHANGES

    async def check_earn_permission(self, adapter: Any) -> tuple[bool, str]:
        """检查交易所是否支持活期理财以及当前 API Key 是否已勾选理财权限。"""
        ex = str(getattr(adapter, "exchange", "")).lower()
        if ex not in _EARN_SUPPORTED_EXCHANGES:
            return (
                False,
                f"{ex.upper()} 暂未开放通用活期理财 API，已降级为收益提醒与闲置资金提示模式",
            )
        try:
            perms = await adapter.check_api_permissions()
            raw = getattr(perms, "raw", {}) or {}
        except Exception as exc:
            logger.warning("earn_permission_probe_failed", exchange=ex, error=str(exc))
            return (False, f"无法探测 {ex.upper()} 理财权限（{exc}），已降级为手动提醒")

        if ex == "binance":
            if bool(raw.get("enableMargin", False)) or bool(raw.get("perm_earn", False)):
                return (True, "已具备 Binance Simple Earn API 权限")
            # Binance /sapi/v1/account/apiRestrictions 若显式标明关闭或无 spots/earn 提示则降级
            if "enableSpotAndMarginTrading" in raw and not raw.get("enableSpotAndMarginTrading"):
                return (False, "Binance Key 仅只读，已降级为 Simple Earn 手动申购提醒")
            if raw.get("enableSimpleEarn") is False:
                return (False, "Binance Key 未勾选 Simple Earn 权限，已降级为收益提醒")
            return (bool(raw.get("enableSimpleEarn", True)), "Binance Simple Earn 权限可用")

        if ex == "okx":
            perm_str = str(raw.get("perm") or "").lower()
            if perm_str == "read_only":
                return (False, "OKX API Key 为只读权限，已降级为余币宝手动申购/赎回提醒")
            return (True, "OKX 余币宝（Savings）API 可用")

        if ex == "bitget":
            auths = [str(a).lower() for a in (raw.get("authorities") or [])]
            if auths and "earn" not in auths and "trade" not in auths:
                return (False, "Bitget Key 未开通理财或交易权限，已降级为活期提醒")
            return (True, "Bitget Simple Earn API 可用")

        return (False, f"{ex.upper()} 已降级为收益提醒模式")

    async def list_flexible_products(
        self,
        adapter: Any,
        *,
        asset: str = "USDT",
    ) -> list[EarnProductInfo]:
        """查询当前可用活期理财产品及已申购仓位。"""
        norm_asset = asset.strip().upper()
        ex = str(getattr(adapter, "exchange", "")).lower()

        if isinstance(adapter, OkxAdapter):
            rows = await adapter._okx_request(
                "GET",
                "/api/v5/finance/savings/balance",
                params={"ccy": norm_asset},
                signed=True,
            )
            products: list[EarnProductInfo] = []
            for row in rows:
                amt = _to_dec_req(row.get("amt"), ZERO)
                rate = _to_dec_req(row.get("rate"), Decimal("0.045"))
                apy = (rate * Decimal("100")) if rate < ONE else rate
                products.append(
                    EarnProductInfo(
                        exchange="okx",
                        asset=str(row.get("ccy") or norm_asset),
                        product_id=f"okx-savings-{norm_asset.lower()}",
                        apy_pct=apy.quantize(Decimal("0.01")),
                        invested_amount=amt,
                        pending_redemption=_to_dec_req(row.get("pendingRedemptAmt"), ZERO),
                        min_purchase=Decimal("1"),
                        estimated_daily_yield=(amt * apy / Decimal("36500")).quantize(
                            Decimal("0.0001")
                        ),
                    )
                )
            return products

        if isinstance(adapter, BinanceAdapter):
            pos_res = await adapter._binance_request(
                "spot",
                "GET",
                "/sapi/v1/simple-earn/flexible/position",
                params={"asset": norm_asset},
                signed=True,
            )
            list_res = await adapter._binance_request(
                "spot",
                "GET",
                "/sapi/v1/simple-earn/flexible/list",
                params={"asset": norm_asset},
                signed=True,
            )
            pos_rows = pos_res.get("rows") if isinstance(pos_res, dict) else []
            pos_by_id = {
                str(p.get("productId") or norm_asset): _to_dec_req(p.get("totalAmount"), ZERO)
                for p in (pos_rows or [])
            }
            list_rows = list_res.get("rows") if isinstance(list_res, dict) else []
            products = []
            for item in list_rows or []:
                pid = str(item.get("productId") or f"{norm_asset}001")
                raw_apr = _to_dec_req(
                    item.get("latestAnnualPercentageRate") or item.get("tierAnnualPercentageRate"),
                    Decimal("0.038"),
                )
                apy = (raw_apr * Decimal("100")) if raw_apr < ONE else raw_apr
                inv = pos_by_id.get(pid, ZERO)
                products.append(
                    EarnProductInfo(
                        exchange="binance",
                        asset=str(item.get("asset") or norm_asset),
                        product_id=pid,
                        apy_pct=apy.quantize(Decimal("0.01")),
                        invested_amount=inv,
                        pending_redemption=ZERO,
                        min_purchase=_to_dec_req(item.get("minPurchaseAmount"), Decimal("0.1")),
                        estimated_daily_yield=(inv * apy / Decimal("36500")).quantize(
                            Decimal("0.0001")
                        ),
                    )
                )
            return products

        if isinstance(adapter, BitgetAdapter):
            data = await adapter._bitget_request(
                "GET",
                "/api/v2/earn/savings/product",
                params={"coin": norm_asset},
                signed=True,
            )
            rows = data if isinstance(data, list) else (data.get("list") or [data] if data else [])
            products = []
            for item in rows:
                apy = _to_dec_req(item.get("apy") or item.get("annualRate"), Decimal("4.20"))
                products.append(
                    EarnProductInfo(
                        exchange="bitget",
                        asset=str(item.get("coin") or norm_asset),
                        product_id=str(item.get("productId") or f"bg-{norm_asset.lower()}"),
                        apy_pct=apy.quantize(Decimal("0.01")),
                        invested_amount=_to_dec_req(item.get("holdAmount"), ZERO),
                        pending_redemption=ZERO,
                        min_purchase=_to_dec_req(item.get("minPurchase"), Decimal("1")),
                    )
                )
            return products

        logger.info("earn_unsupported_exchange_fallback", exchange=ex, asset=norm_asset)
        return []

    async def execute_earn_action(
        self,
        adapter: Any,
        *,
        action: str,
        asset: str,
        amount: Decimal,
        product_id: str | None = None,
        estimated_apy_pct: Decimal = Decimal("4.50"),
    ) -> EarnOperationResult:
        """申购或赎回活期理财；若权限未开启或交易所不支持，则返回 reminder_only 降级结果。"""
        norm_action = action.strip().lower()
        if norm_action not in {"subscribe", "redeem"}:
            raise ValidationError("理财操作仅支持 subscribe 或 redeem")
        if amount <= ZERO:
            raise ValidationError("理财申购/赎回金额必须大于 0")

        norm_asset = asset.strip().upper()
        ex = str(getattr(adapter, "exchange", "")).lower()
        has_perm, reason = await self.check_earn_permission(adapter)
        est_annual = (amount * estimated_apy_pct / Decimal("100")).quantize(Decimal("0.01"))
        if not has_perm:
            action_cn = "申购" if norm_action == "subscribe" else "赎回"
            return EarnOperationResult(
                exchange=ex,
                asset=norm_asset,
                action=norm_action,
                amount=amount,
                mode="reminder_only",
                success=False,
                message=(
                    f"{reason}。建议手动前往 {ex.upper()} 理财页{action_cn} "
                    f"{amount} {norm_asset}（参考年化约 {estimated_apy_pct}%，"
                    f"年息约 {est_annual} U）"
                ),
                estimated_annual_yield_usdt=est_annual,
            )

        if isinstance(adapter, OkxAdapter):
            side_code = "purchase" if norm_action == "subscribe" else "redempt"
            rows = await adapter._okx_request(
                "POST",
                "/api/v5/finance/savings/purchase-redemption",
                json_body={
                    "ccy": norm_asset,
                    "amt": str(amount),
                    "side": side_code,
                    "rate": "0.01",
                },
                signed=True,
            )
            row = rows[0] if rows else {}
            return EarnOperationResult(
                exchange="okx",
                asset=norm_asset,
                action=norm_action,
                amount=amount,
                mode="executed",
                success=True,
                message=f"OKX 余币宝 {side_code} 成功：{amount} {norm_asset}",
                order_ref=str(row.get("ordId") or f"okx-{side_code}-{norm_asset}"),
                estimated_annual_yield_usdt=est_annual,
            )

        if isinstance(adapter, BinanceAdapter):
            pid = product_id or f"{norm_asset}001"
            path = (
                "/sapi/v1/simple-earn/flexible/subscribe"
                if norm_action == "subscribe"
                else "/sapi/v1/simple-earn/flexible/redeem"
            )
            res = await adapter._binance_request(
                "spot",
                "POST",
                path,
                params={"productId": pid, "amount": str(amount)},
                signed=True,
            )
            ref = str(
                (res or {}).get("purchaseId")
                or (res or {}).get("redeemId")
                or f"bn-earn-{pid}"
            )
            return EarnOperationResult(
                exchange="binance",
                asset=norm_asset,
                action=norm_action,
                amount=amount,
                mode="executed",
                success=bool((res or {}).get("success", True)),
                message=f"Binance Simple Earn {norm_action} 已提交：{amount} {norm_asset}",
                order_ref=ref,
                estimated_annual_yield_usdt=est_annual,
            )

        if isinstance(adapter, BitgetAdapter):
            path = (
                "/api/v2/earn/savings/subscribe"
                if norm_action == "subscribe"
                else "/api/v2/earn/savings/redeem"
            )
            res = await adapter._bitget_request(
                "POST",
                path,
                json_body={
                    "productId": product_id or f"bg-{norm_asset.lower()}",
                    "amount": str(amount),
                },
                signed=True,
            )
            ref = str((res or {}).get("orderId") or f"bg-earn-{norm_asset}")
            return EarnOperationResult(
                exchange="bitget",
                asset=norm_asset,
                action=norm_action,
                amount=amount,
                mode="executed",
                success=True,
                message=f"Bitget Simple Earn {norm_action} 已提交：{amount} {norm_asset}",
                order_ref=ref,
                estimated_annual_yield_usdt=est_annual,
            )

        return EarnOperationResult(
            exchange=ex,
            asset=norm_asset,
            action=norm_action,
            amount=amount,
            mode="reminder_only",
            success=False,
            message=f"{ex.upper()} 暂未支持直连活期理财接口，请手动操作",
            estimated_annual_yield_usdt=est_annual,
        )

    async def redeem_and_prepare_order_intent(
        self,
        adapter: Any,
        *,
        tenant_id: str,
        user_id: str,
        bot_id: str,
        credential_id: str,
        symbol: str,
        side: OrderSide,
        redeem_usdt: Decimal,
        order_quantity: Decimal,
        reference_price: Decimal,
        stop_loss_price: Decimal,
        leverage: Decimal = ONE,
        market_type: MarketType = MarketType.SPOT,
        order_type: OrderType = OrderType.LIMIT,
    ) -> tuple[EarnOperationResult, OrderIntent]:
        """先从活期理财赎回资金，再构造必须经 Lynx Shield 审批的 OrderIntent（禁绕过）。"""
        if redeem_usdt <= ZERO or order_quantity <= ZERO or reference_price <= ZERO:
            raise ValidationError("赎回金额、下单数量与参考价均须大于 0")
        redeem_res = await self.execute_earn_action(
            adapter,
            action="redeem",
            asset="USDT",
            amount=redeem_usdt,
        )
        ex_str = str(getattr(adapter, "exchange", "okx")).lower()
        env_raw = getattr(adapter, "env", AccountEnvironment.DEMO)
        env_enum = (
            env_raw
            if isinstance(env_raw, AccountEnvironment)
            else AccountEnvironment(str(env_raw).lower())
        )
        intent = OrderIntent(
            intent_id=f"earn-redeem-{uuid4().hex[:12]}",
            tenant_id=tenant_id,
            user_id=user_id,
            bot_id=bot_id,
            credential_id=credential_id,
            exchange=ExchangeId(ex_str),
            environment=env_enum,
            market_type=market_type,
            symbol=symbol,
            side=side,
            order_type=order_type,
            quantity=order_quantity,
            price=reference_price,
            reference_price=reference_price,
            stop_loss_price=stop_loss_price,
            leverage=leverage,
            strategy_code="earn_backed_grid",
        )
        return redeem_res, intent
