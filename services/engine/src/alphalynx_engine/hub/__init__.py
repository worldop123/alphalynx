"""Lynx Hub 社区引擎：系统核验业绩计算、防篡改 HMAC 凭证、跟单路由与防作弊。"""

from alphalynx_engine.hub.community import (
    AntiCheatDetector,
    CopyExecutionOutcome,
    CopyTradingEngine,
    LeaderTradeSignal,
    VerifiedBotStats,
    compute_verified_bot_metrics,
)
from alphalynx_engine.hub.verifiable_track_record import (
    TrackRecordVerificationResult,
    VerifiableTrackRecord,
    VerifiableTrackRecordService,
    env_badge_label,
)

__all__ = [
    "AntiCheatDetector",
    "CopyExecutionOutcome",
    "CopyTradingEngine",
    "LeaderTradeSignal",
    "TrackRecordVerificationResult",
    "VerifiableTrackRecord",
    "VerifiableTrackRecordService",
    "VerifiedBotStats",
    "compute_verified_bot_metrics",
    "env_badge_label",
]
