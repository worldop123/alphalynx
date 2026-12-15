"""防篡改可验证业绩（HMAC-SHA256）生成、隐私脱敏、实盘/模拟标识与公开验真服务。"""

import hashlib
import hmac
import json
import os
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from alphalynx_shared.db.models import Bot, EquitySnapshot
from alphalynx_shared.enums import AccountEnvironment
from alphalynx_shared.types import ZERO, to_utc_ms, utc_now

from alphalynx_engine.hub.community import VerifiedBotStats, compute_verified_bot_metrics


def env_badge_label(environment: str) -> tuple[bool, str]:
    """统一区分实盘与各类模拟盘环境标识，杜绝模糊包装。"""
    normalized = environment.strip().lower()
    if normalized == AccountEnvironment.LIVE.value:
        return False, "实盘 LIVE"
    if normalized == AccountEnvironment.TESTNET.value:
        return True, "模拟 TESTNET"
    if normalized == AccountEnvironment.SHADOW.value:
        return True, "模拟 SHADOW"
    return True, "模拟 DEMO"


@dataclass(frozen=True, slots=True)
class VerifiableTrackRecord:
    """可公开分享并支持 HMAC-SHA256 防篡改校验的系统核验业绩凭证。"""

    record_id: str
    share_token: str
    bot_id_fingerprint: str
    strategy_code: str
    verified_env: str
    is_simulated: bool
    env_badge: str
    roi_pct: Decimal
    sharpe_ratio: Decimal
    max_drawdown_pct: Decimal
    running_days: int
    total_fills: int
    amounts_masked: bool
    initial_equity_usdt: Decimal | None
    current_equity_usdt: Decimal | None
    net_pnl_usdt: Decimal | None
    issued_at_ms: int
    signature_alg: str
    hmac_signature: str
    verify_url: str
    qr_payload: str

    def canonical_payload(self) -> dict[str, Any]:
        """提取用于 HMAC-SHA256 签名的规范字段字典（顺序固定、无浮点误差）。"""
        return {
            "record_id": self.record_id,
            "share_token": self.share_token,
            "bot_id_fingerprint": self.bot_id_fingerprint,
            "strategy_code": self.strategy_code,
            "verified_env": self.verified_env,
            "is_simulated": self.is_simulated,
            "env_badge": self.env_badge,
            "roi_pct": str(self.roi_pct),
            "sharpe_ratio": str(self.sharpe_ratio),
            "max_drawdown_pct": str(self.max_drawdown_pct),
            "running_days": self.running_days,
            "total_fills": self.total_fills,
            "amounts_masked": self.amounts_masked,
            "initial_equity_usdt": (
                str(self.initial_equity_usdt) if self.initial_equity_usdt is not None else None
            ),
            "current_equity_usdt": (
                str(self.current_equity_usdt) if self.current_equity_usdt is not None else None
            ),
            "net_pnl_usdt": str(self.net_pnl_usdt) if self.net_pnl_usdt is not None else None,
            "issued_at_ms": self.issued_at_ms,
        }


@dataclass(frozen=True, slots=True)
class TrackRecordVerificationResult:
    """只读公开验真页与校验接口返回的完整性结论。"""

    record_id: str
    valid: bool
    tampered: bool
    is_simulated: bool
    env_badge: str
    amounts_masked: bool
    reason: str


class VerifiableTrackRecordService:
    """基于平台真实成交与净值快照签发不可篡改业绩证明。

    绝对禁止接受手工填写收益率/净值指标。
    """

    def __init__(
        self,
        *,
        signing_secret: str | None = None,
        public_base_url: str = "https://alphalynx.io",
    ) -> None:
        env_secret = os.getenv("ALPHALYNX_TRACK_RECORD_SECRET")
        if signing_secret:
            self._secret = signing_secret.encode("utf-8")
        elif env_secret:
            self._secret = env_secret.encode("utf-8")
        else:
            # 缺省生成进程内高熵随机密钥，避免源码中出现任何静态硬编码密钥
            self._secret = secrets.token_bytes(32)
        self._public_base_url = public_base_url.rstrip("/")

    def sign_canonical_dict(self, payload: dict[str, Any]) -> str:
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hmac.new(self._secret, serialized.encode("utf-8"), hashlib.sha256).hexdigest()

    def issue_from_bot(
        self,
        *,
        bot: Bot,
        snapshots: list[EquitySnapshot],
        fills_count: int,
        hide_absolute_amounts: bool = True,
        now: datetime | None = None,
    ) -> VerifiableTrackRecord:
        """从系统私有成交与净值快照计算业绩指标，生成 HMAC-SHA256 可验证凭证。"""
        stats: VerifiedBotStats = compute_verified_bot_metrics(
            bot, snapshots, fills_count, now=now
        )
        ordered = sorted(snapshots, key=lambda s: s.snapshot_at)
        initial_eq = (
            ordered[0].equity_usdt
            if ordered and ordered[0].equity_usdt > ZERO
            else bot.allocated_equity_usdt
        )
        current_eq = ordered[-1].equity_usdt if ordered else bot.current_equity_usdt
        net_pnl = (current_eq - initial_eq).quantize(Decimal("0.01"))

        is_sim, badge = env_badge_label(stats.verified_env)
        record_id = f"tr-{uuid.uuid4().hex[:14]}"
        share_token = f"v_{secrets.token_urlsafe(12)}"
        bot_fp = hashlib.sha256(str(bot.id).encode("utf-8")).hexdigest()[:16]
        issued_ms = to_utc_ms(now or utc_now())
        verify_url = f"{self._public_base_url}/verify/track-record/{share_token}"
        qr_payload = f"{verify_url}?record_id={record_id}"

        unsigned = VerifiableTrackRecord(
            record_id=record_id,
            share_token=share_token,
            bot_id_fingerprint=bot_fp,
            strategy_code=bot.strategy_code,
            verified_env=stats.verified_env,
            is_simulated=is_sim,
            env_badge=badge,
            roi_pct=stats.roi_pct,
            sharpe_ratio=stats.sharpe_ratio,
            max_drawdown_pct=stats.max_drawdown_pct,
            running_days=stats.running_days,
            total_fills=stats.total_fills,
            amounts_masked=hide_absolute_amounts,
            initial_equity_usdt=None if hide_absolute_amounts else initial_eq,
            current_equity_usdt=None if hide_absolute_amounts else current_eq,
            net_pnl_usdt=None if hide_absolute_amounts else net_pnl,
            issued_at_ms=issued_ms,
            signature_alg="HMAC-SHA256",
            hmac_signature="",
            verify_url=verify_url,
            qr_payload=qr_payload,
        )
        sig = self.sign_canonical_dict(unsigned.canonical_payload())
        return VerifiableTrackRecord(
            record_id=unsigned.record_id,
            share_token=unsigned.share_token,
            bot_id_fingerprint=unsigned.bot_id_fingerprint,
            strategy_code=unsigned.strategy_code,
            verified_env=unsigned.verified_env,
            is_simulated=unsigned.is_simulated,
            env_badge=unsigned.env_badge,
            roi_pct=unsigned.roi_pct,
            sharpe_ratio=unsigned.sharpe_ratio,
            max_drawdown_pct=unsigned.max_drawdown_pct,
            running_days=unsigned.running_days,
            total_fills=unsigned.total_fills,
            amounts_masked=unsigned.amounts_masked,
            initial_equity_usdt=unsigned.initial_equity_usdt,
            current_equity_usdt=unsigned.current_equity_usdt,
            net_pnl_usdt=unsigned.net_pnl_usdt,
            issued_at_ms=unsigned.issued_at_ms,
            signature_alg="HMAC-SHA256",
            hmac_signature=sig,
            verify_url=verify_url,
            qr_payload=qr_payload,
        )

    def verify_record(self, record: VerifiableTrackRecord) -> TrackRecordVerificationResult:
        """重新计算规范载荷 HMAC-SHA256 摘要，精准识别任何数字或环境字段篡改。"""
        expected = self.sign_canonical_dict(record.canonical_payload())
        is_valid = hmac.compare_digest(expected, record.hmac_signature)
        return TrackRecordVerificationResult(
            record_id=record.record_id,
            valid=is_valid,
            tampered=not is_valid,
            is_simulated=record.is_simulated,
            env_badge=record.env_badge,
            amounts_masked=record.amounts_masked,
            reason=(
                "HMAC-SHA256 签名校验通过，业绩与环境数据未被篡改"
                if is_valid
                else "HMAC-SHA256 签名校验失败，业绩字段或环境标识疑似已被篡改"
            ),
        )

    def build_marketplace_card(
        self,
        *,
        bot: Bot,
        snapshots: list[EquitySnapshot],
        fills_count: int,
        title: str,
        creator_alias: str,
        hide_absolute_amounts: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """为 Lynx Hub 策略市场与跟单广场输出带 HMAC 签名核验的展示卡片（自动标明实盘/模拟）。"""
        rec = self.issue_from_bot(
            bot=bot,
            snapshots=snapshots,
            fills_count=fills_count,
            hide_absolute_amounts=hide_absolute_amounts,
            now=now,
        )
        return {
            "title": title,
            "creator_alias": creator_alias,
            "record_id": rec.record_id,
            "share_token": rec.share_token,
            "strategy_code": rec.strategy_code,
            "is_simulated": rec.is_simulated,
            "env_badge": rec.env_badge,
            "roi_pct": str(rec.roi_pct),
            "sharpe_ratio": str(rec.sharpe_ratio),
            "max_drawdown_pct": str(rec.max_drawdown_pct),
            "running_days": rec.running_days,
            "total_fills": rec.total_fills,
            "amounts_masked": rec.amounts_masked,
            "hmac_signature": rec.hmac_signature,
            "verify_url": rec.verify_url,
            "qr_payload": rec.qr_payload,
            "risk_disclaimer": "历史系统核验表现不代表未来收益；所有跟单仍须独立通过风控审核",
        }
