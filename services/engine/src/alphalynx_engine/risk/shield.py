"""Lynx Shield 硬编码风控引擎实现。

核心安全原则：
1. 拥有绝对一票否决权：所有策略与 AI 决策必须经由责任链审核后才能签发 RiskApprovalToken。
2. 支持按规则链修改订单（缩量 REDUCE / 按 ATR 自动补充止损），并在放行令牌上绑定最终数量。
3. 极限模式硬约束：默认关闭、账户权益 <= 200U、必须签署高风险告知。
4. 日亏损熔断与总回撤熔断在任何模式下不可关闭。
5. 合规防自成交：支持跨账户/跨机器人检测，并生成交易所 STP 原生参数。
"""

import hashlib
import hmac
import uuid
from decimal import Decimal

from alphalynx_shared.enums import (
    OrderSide,
    RiskDecision,
    RiskEventSeverity,
    RiskRuleAction,
)
from alphalynx_shared.logging import get_logger
from alphalynx_shared.types import to_utc_ms, utc_now

from alphalynx_engine.risk.audit import PlatformRiskController, RiskAuditService
from alphalynx_engine.risk.models import (
    AccountRiskSnapshot,
    OrderIntent,
    RestingOrderRef,
    RiskApprovalToken,
    RiskChainState,
    RiskEvaluationContext,
    RiskEvaluationResult,
    RiskPolicy,
    RuleTraceEntry,
)
from alphalynx_engine.risk.rules import RiskRule, RiskRuleChain

logger = get_logger(__name__)


class RiskTokenVerificationError(PermissionError):
    """未携带有效风控令牌或令牌被篡改/过期，禁止进入执行层。"""


class LynxShield:
    """硬编码量化风控引擎与防伪放行令牌签发器（底层驱动六层责任链）。"""

    def __init__(
        self,
        *,
        signing_secret: str,
        token_ttl_ms: int = 30_000,
        rules: list[RiskRule] | None = None,
        audit_service: RiskAuditService | None = None,
        platform_controller: PlatformRiskController | None = None,
    ) -> None:
        if len(signing_secret.encode()) < 16:
            raise ValueError("Lynx Shield 签名密钥长度至少 16 字节")
        self._secret = signing_secret.encode()
        self._token_ttl_ms = token_ttl_ms
        self._chain = RiskRuleChain(rules=rules)
        self._audit = audit_service
        self._platform = platform_controller

    @property
    def rule_chain(self) -> RiskRuleChain:
        """返回当前风控责任链实例。"""
        return self._chain

    def _compute_signature(
        self,
        *,
        token_id: str,
        intent_id: str,
        bot_id: str,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal | None,
        issued_at_ms: int,
        expires_at_ms: int,
    ) -> str:
        price_str = format(price, "f") if price is not None else "MARKET"
        payload = (
            f"{token_id}|{intent_id}|{bot_id}|{symbol}|{side.value}|"
            f"{format(quantity, 'f')}|{price_str}|{issued_at_ms}|{expires_at_ms}"
        )
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    def verify_token(self, token: RiskApprovalToken | None, intent: OrderIntent) -> None:
        """执行层强制调用：校验风控令牌存在性、绑定参数一致性与有效期。"""
        if token is None:
            raise RiskTokenVerificationError("严禁绕过 Lynx Shield 风控引擎直接下单")
        now_ms = to_utc_ms(utc_now())
        if now_ms > token.expires_at_ms:
            raise RiskTokenVerificationError("风控放行令牌已过期，请重新风控评估")
        if (
            token.intent_id != intent.intent_id
            or token.bot_id != intent.bot_id
            or token.symbol != intent.symbol
            or token.side != intent.side
            or token.quantity != intent.quantity
            or token.price != intent.price
        ):
            raise RiskTokenVerificationError("风控放行令牌与下单意图参数不一致")

        expected_sig = self._compute_signature(
            token_id=token.token_id,
            intent_id=token.intent_id,
            bot_id=token.bot_id,
            symbol=token.symbol,
            side=token.side,
            quantity=token.quantity,
            price=token.price,
            issued_at_ms=token.issued_at_ms,
            expires_at_ms=token.expires_at_ms,
        )
        if not hmac.compare_digest(expected_sig, token.signature):
            raise RiskTokenVerificationError("风控放行令牌签名校验失败")

    def evaluate(
        self,
        intent: OrderIntent,
        *,
        policy: RiskPolicy,
        account: AccountRiskSnapshot,
        resting_orders: tuple[RestingOrderRef, ...] = (),
        context: RiskEvaluationContext | None = None,
    ) -> RiskEvaluationResult:
        """对下单意图执行六层责任链风控评估（同步热路径）。"""
        eff_ctx = context
        if eff_ctx is None and self._platform is not None:
            eff_ctx = RiskEvaluationContext(platform=self._platform.snapshot())
        elif eff_ctx is not None and self._platform is not None:
            plat_snap = self._platform.snapshot()
            # 合并平台控制器最新紧急开关状态（不覆盖测试手动传入的更严格状态）
            merged_ex = eff_ctx.platform.paused_exchanges | plat_snap.paused_exchanges
            eff_ctx = RiskEvaluationContext(
                market=eff_ctx.market,
                bot=eff_ctx.bot,
                exposure=eff_ctx.exposure,
                platform=type(eff_ctx.platform)(
                    global_emergency_stop=(
                        eff_ctx.platform.global_emergency_stop or plat_snap.global_emergency_stop
                    ),
                    paused_exchanges=merged_ex,
                    btc_5m_change_pct=(
                        eff_ctx.platform.btc_5m_change_pct
                        if eff_ctx.platform.btc_5m_change_pct != Decimal("0")
                        else plat_snap.btc_5m_change_pct
                    ),
                    extreme_market_threshold_pct=eff_ctx.platform.extreme_market_threshold_pct,
                    emergency_stop_reason=(
                        plat_snap.emergency_stop_reason
                        if plat_snap.global_emergency_stop
                        else eff_ctx.platform.emergency_stop_reason
                    ),
                ),
                config=eff_ctx.config,
                cross_account_orders=eff_ctx.cross_account_orders,
            )

        enforce_sl = (
            policy.require_stop_loss
            if policy.require_stop_loss is not None
            else (context.config.require_stop_loss if context is not None else False)
        )
        state = RiskChainState(
            original_intent=intent,
            working_intent=intent,
            policy=policy,
            account=account,
            resting_orders=resting_orders,
            context=eff_ctx,
            enforce_stop_loss=enforce_sl,
        )

        verdict = self._chain.run(state)
        traces = tuple(state.traces)

        if verdict.action == RiskRuleAction.REJECT:
            decision = (
                RiskDecision.CIRCUIT_BREAK if verdict.circuit_break else RiskDecision.REJECTED
            )
            logger.warning(
                "lynx_shield_order_rejected",
                bot_id=intent.bot_id,
                symbol=intent.symbol,
                rule_code=verdict.rule_code,
                decision=decision.value,
                reason=verdict.reason,
            )
            return RiskEvaluationResult(
                decision=decision,
                rule_code=verdict.rule_code,
                severity=verdict.severity,
                reason=verdict.reason,
                token=None,
                metrics=verdict.metrics,
                adjusted_intent=state.working_intent,
                was_reduced=False,
                applied_rules=traces,
                stp_params=dict(state.stp_params),
                auto_pause_bot=state.auto_pause_bot or verdict.auto_pause_bot,
                circuit_break_action=(
                    policy.circuit_breaker_action if verdict.circuit_break else None
                ),
            )

        final_intent = state.working_intent
        was_reduced = (
            final_intent.quantity != intent.quantity
            or final_intent.stop_loss_price != intent.stop_loss_price
            or final_intent.price != intent.price
        )
        final_rule = (
            "REDUCE_ONLY_APPROVED"
            if intent.reduce_only
            else ("RISK_CHECKS_REDUCED_APPROVED" if was_reduced else "RISK_CHECKS_PASSED")
        )
        final_reason = (
            f"Lynx Shield 风控审核通过（订单已自动修正: 数量 {intent.quantity} -> "
            f"{final_intent.quantity}, 止损={final_intent.stop_loss_price}）"
            if was_reduced
            else "Lynx Shield 风控审核通过"
        )
        res = self._approve(
            final_intent,
            rule_code=final_rule,
            reason=final_reason,
            was_reduced=was_reduced,
            applied_rules=traces,
            stp_params=dict(state.stp_params),
        )
        return res

    async def evaluate_and_audit(
        self,
        intent: OrderIntent,
        *,
        policy: RiskPolicy,
        account: AccountRiskSnapshot,
        resting_orders: tuple[RestingOrderRef, ...] = (),
        context: RiskEvaluationContext | None = None,
    ) -> RiskEvaluationResult:
        """执行六层风控评估并将所有决策（含通过/缩量/拒绝/熔断）落库 risk_events 及发通知。"""
        if self._platform is not None:
            await self._platform.refresh()
        result = self.evaluate(
            intent,
            policy=policy,
            account=account,
            resting_orders=resting_orders,
            context=context,
        )
        if self._audit is not None:
            await self._audit.record_decision(intent, result)
        return result

    def _approve(
        self,
        intent: OrderIntent,
        *,
        rule_code: str,
        reason: str = "Lynx Shield 风控审核通过",
        was_reduced: bool = False,
        applied_rules: tuple[RuleTraceEntry, ...] = (),
        stp_params: dict[str, str] | None = None,
    ) -> RiskEvaluationResult:
        now_ms = to_utc_ms(utc_now())
        expires_ms = now_ms + self._token_ttl_ms
        token_id = uuid.uuid4().hex
        sig = self._compute_signature(
            token_id=token_id,
            intent_id=intent.intent_id,
            bot_id=intent.bot_id,
            symbol=intent.symbol,
            side=intent.side,
            quantity=intent.quantity,
            price=intent.price,
            issued_at_ms=now_ms,
            expires_at_ms=expires_ms,
        )
        token = RiskApprovalToken(
            token_id=token_id,
            intent_id=intent.intent_id,
            bot_id=intent.bot_id,
            symbol=intent.symbol,
            side=intent.side,
            quantity=intent.quantity,
            price=intent.price,
            issued_at_ms=now_ms,
            expires_at_ms=expires_ms,
            signature=sig,
        )
        return RiskEvaluationResult(
            decision=RiskDecision.APPROVED,
            rule_code=rule_code,
            severity=RiskEventSeverity.INFO,
            reason=reason,
            token=token,
            adjusted_intent=intent,
            was_reduced=was_reduced,
            applied_rules=applied_rules,
            stp_params=stp_params or {},
        )
