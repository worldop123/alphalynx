"""AlphaLynx · 灵犀 核心多租户数据库模型定义。"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from alphalynx_shared.db.base import (
    Base,
    DecimalNumeric,
    TenantMixin,
    TimestampMixin,
)
from alphalynx_shared.enums import (
    AccountEnvironment,
    BacktestStatus,
    BotStatus,
    CircuitBreakerAction,
    ExchangeId,
    InvitationStatus,
    LoginMethod,
    MarketType,
    OrderSide,
    OrderStatus,
    OrderType,
    RadarOpportunityType,
    RiskDecision,
    RiskEventSeverity,
    RoleCode,
    TradingMode,
)
from alphalynx_shared.types import ZERO, utc_now


class Tenant(Base, TimestampMixin):
    """租户实体表（支持白标定制、自定义域名、独立配色与收益分成结算）。"""

    __tablename__ = "tenants"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    plan_tier: Mapped[str] = mapped_column(String(32), default="free", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    custom_domain: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    ssl_auto_issued: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    brand_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    logo_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    theme_config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    landing_copy_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    email_templates_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    telegram_bot_username: Mapped[str | None] = mapped_column(String(80), nullable=True)
    telegram_bot_token_enc: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    support_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    custom_plans_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    revenue_share_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("20"), nullable=False
    )


class User(Base, TimestampMixin):
    """平台用户表（归属于租户）。"""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai", nullable=False)
    locale: Mapped[str] = mapped_column(String(16), default="zh-CN", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    failed_login_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    totp_secret_encrypted: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    totp_recovery_codes_hash: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    google_sub: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    invite_code: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    inviter_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    last_login_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_login_country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quiet_hours_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    quiet_hours_start: Mapped[str] = mapped_column(String(8), default="23:00", nullable=False)
    quiet_hours_end: Mapped[str] = mapped_column(String(8), default="08:00", nullable=False)
    quiet_hours_tz: Mapped[str] = mapped_column(String(64), default="Asia/Shanghai", nullable=False)


class UserProfile(Base, TenantMixin, TimestampMixin):
    """用户资料与合规协议签署记录表（记录用户协议、隐私政策、风险告知书时间与版本）。"""

    __tablename__ = "user_profiles"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_profiles_user_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    terms_accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    terms_version: Mapped[str] = mapped_column(String(32), nullable=False)
    privacy_accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    privacy_version: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_disclosure_accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    risk_disclosure_version: Mapped[str] = mapped_column(String(32), nullable=False)
    extreme_risk_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    extreme_risk_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    bio: Mapped[str | None] = mapped_column(String(500), nullable=True)


class Role(Base, TimestampMixin):
    """RBAC 系统角色表（super_admin / operator / support / agent / user）。"""

    __tablename__ = "roles"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, default=RoleCode.USER
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Permission(Base, TimestampMixin):
    """RBAC 细粒度权限点定义表。"""

    __tablename__ = "permissions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    resource: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(String(255), default="", nullable=False)


class RolePermission(Base):
    """角色与权限关联表。"""

    __tablename__ = "role_permissions"
    __table_args__ = (
        UniqueConstraint("role_id", "permission_id", name="uq_role_permissions_pair"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), nullable=False
    )
    permission_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False
    )


class UserRole(Base, TenantMixin, TimestampMixin):
    """用户与角色关联表（受租户 RLS 保护）。"""

    __tablename__ = "user_roles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "role_id", name="uq_user_roles_triple"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    role_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), nullable=False
    )
    assigned_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)


class Device(Base, TenantMixin, TimestampMixin):
    """用户登录设备管理表。"""

    __tablename__ = "devices"
    __table_args__ = (
        UniqueConstraint("user_id", "device_fingerprint", name="uq_devices_user_fingerprint"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    device_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    device_name: Mapped[str] = mapped_column(String(120), nullable=False)
    user_agent: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    last_ip: Mapped[str] = mapped_column(String(64), nullable=False)
    last_country: Mapped[str] = mapped_column(String(64), default="UNKNOWN", nullable=False)
    is_trusted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class LoginLog(Base, TenantMixin):
    """登录与异地异常登录审计日志表。"""

    __tablename__ = "login_logs"
    __table_args__ = (Index("ix_login_logs_user_occurred", "user_id", "occurred_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    ip_address: Mapped[str] = mapped_column(String(64), nullable=False)
    geo_country: Mapped[str] = mapped_column(String(64), default="UNKNOWN", nullable=False)
    geo_city: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    user_agent: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    device_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    login_method: Mapped[str] = mapped_column(
        String(32), default=LoginMethod.PASSWORD, nullable=False
    )
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_anomalous_location: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class AuditLog(Base, TenantMixin):
    """全平台安全与管理操作审计日志表。"""

    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_tenant_occurred", "tenant_id", "occurred_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class Invitation(Base, TenantMixin, TimestampMixin):
    """邀请码与多级上下级返佣关系表。"""

    __tablename__ = "invitations"
    __table_args__ = (Index("ix_invitations_inviter_status", "inviter_user_id", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    inviter_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    invitee_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    invite_code: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    level: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    # 记录直属与间接上级链（自顶向下或由近及远 [direct_inviter, upline_2, ...]），用于后续多级返佣
    parent_chain_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), default=InvitationStatus.PENDING, nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RefreshTokenRecord(Base, TenantMixin, TimestampMixin):
    """Refresh Token 轮换家族与吊销黑名单持久化表。"""

    __tablename__ = "refresh_tokens"
    __table_args__ = (Index("ix_refresh_tokens_family_id", "family_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), nullable=True
    )
    jti: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    family_id: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replaced_by_jti: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ExchangeCredential(Base, TenantMixin, TimestampMixin):
    """用户绑定的交易所 API 凭证表（只存信封密文与不可逆指纹，绝不存明文）。"""

    __tablename__ = "exchange_credentials"
    __table_args__ = (
        CheckConstraint(
            "has_withdraw_permission = false",
            name="no_withdraw_permission_allowed",
        ),
        UniqueConstraint(
            "tenant_id",
            "exchange",
            "environment",
            "key_fingerprint",
            name="uq_credential_fingerprint_per_tenant_env",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default=ExchangeId.OKX)
    environment: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AccountEnvironment.DEMO
    )
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    masked_api_key: Mapped[str] = mapped_column(String(64), nullable=False)
    key_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    encrypted_envelope: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    permissions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    has_withdraw_permission: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ws_status: Mapped[str] = mapped_column(String(32), default="disconnected", nullable=False)
    last_reconciled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class TradingModeConfig(Base, TimestampMixin):
    """平台级交易模式配置表（严格映射 PROJECT_SPEC.md，支持后台安全微调）。"""

    __tablename__ = "trading_modes"
    __table_args__ = (
        CheckConstraint(
            "is_circuit_breaker_enabled = true",
            name="tm_circuit_breakers_always_enabled",
        ),
        CheckConstraint(
            "CAST(max_leverage AS NUMERIC) >= 1 AND CAST(max_leverage AS NUMERIC) <= 20",
            name="tm_safe_max_leverage",
        ),
        CheckConstraint(
            (
                "CAST(daily_loss_limit_pct AS NUMERIC) > 0 AND "
                "CAST(max_drawdown_limit_pct AS NUMERIC) > 0"
            ),
            name="tm_positive_circuit_breaker_thresholds",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    mode: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    label_zh: Mapped[str] = mapped_column(String(64), nullable=False)
    max_leverage: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    risk_per_trade_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    daily_loss_limit_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    max_drawdown_limit_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    allowed_strategies: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    circuit_breaker_action: Mapped[str] = mapped_column(
        String(32), default=CircuitBreakerAction.STOP_NEW_ORDERS.value, nullable=False
    )
    is_circuit_breaker_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    enabled_by_default: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    max_equity_usdt: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    requires_risk_disclosure: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)


class TradingModeProfile(Base, TenantMixin, TimestampMixin):
    """交易模式与风控配置表（日亏损与总回撤熔断不可关闭）。"""

    __tablename__ = "trading_mode_profiles"
    __table_args__ = (
        CheckConstraint(
            "is_circuit_breaker_enabled = true",
            name="circuit_breakers_always_enabled",
        ),
        CheckConstraint("max_leverage >= 1", name="positive_max_leverage"),
        CheckConstraint(
            "daily_loss_limit_pct > 0 AND max_drawdown_limit_pct > 0",
            name="positive_circuit_breaker_thresholds",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default=TradingMode.STEADY)
    max_leverage: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    risk_per_trade_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    daily_loss_limit_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    max_drawdown_limit_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    allowed_strategies: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    is_circuit_breaker_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    extreme_risk_acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Bot(Base, TenantMixin, TimestampMixin):
    """量化交易机器人实例表。"""

    __tablename__ = "bots"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    credential_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_credentials.id", ondelete="RESTRICT"),
        nullable=False,
    )
    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trading_mode_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[str] = mapped_column(
        String(16), nullable=False, default=AccountEnvironment.DEMO
    )
    market_type: Mapped[str] = mapped_column(
        String(24), nullable=False, default=MarketType.LINEAR_PERP
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    trading_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default=TradingMode.STEADY
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=BotStatus.DRAFT)
    strategy_params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    allocated_equity_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    current_equity_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    peak_equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    daily_pnl_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    mode: Mapped[str] = mapped_column(String(24), default="paper", nullable=False)
    symbols_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    realized_pnl_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    unrealized_pnl_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    total_fees_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    total_funding_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    total_return_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    max_drawdown_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    strategy_state_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    latest_backtest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("backtest_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    paper_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    universe_config_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    dynamic_position_config_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    radar_risk_acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    promotion_risk_acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    vault_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("vaults.id", ondelete="SET NULL"),
        nullable=True,
    )
    earn_scheme: Mapped[str | None] = mapped_column(String(48), nullable=True)
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    is_pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    source_bot_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    notification_mode: Mapped[str] = mapped_column(
        String(24), default="smart_summary", nullable=False
    )

    @property
    def strategy_key(self) -> str:
        """统一策略标识别名。"""
        return self.strategy_code

    @property
    def params(self) -> dict[str, Any]:
        """策略参数别名。"""
        return self.strategy_params

    @property
    def allocated_capital(self) -> Decimal:
        """分配资金别名。"""
        return self.allocated_equity_usdt


class StrategyOrder(Base, TenantMixin, TimestampMixin):
    """策略与手动同步订单表（所有金额/数量使用 Decimal）。"""

    __tablename__ = "strategy_orders"
    __table_args__ = (Index("ix_strategy_orders_bot_created", "bot_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    credential_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_credentials.id", ondelete="RESTRICT"),
        nullable=False,
    )
    client_order_id: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False, default=OrderSide.BUY)
    order_type: Mapped[str] = mapped_column(String(24), nullable=False, default=OrderType.LIMIT)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=OrderStatus.PENDING_RISK
    )
    quantity: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    filled_quantity: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    avg_fill_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    fee_amount: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    fee_currency: Mapped[str | None] = mapped_column(String(24), nullable=True)
    risk_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_manual_sync: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class ExecutionFill(Base, TenantMixin, TimestampMixin):
    """逐笔成交明细表。"""

    __tablename__ = "execution_fills"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("strategy_orders.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    exchange_trade_id: Mapped[str] = mapped_column(String(128), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    price: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    quantity: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    fee_amount: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    fee_currency: Mapped[str | None] = mapped_column(String(24), nullable=True)
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PositionSnapshot(Base, TenantMixin):
    """仓位与强平距离时序快照表（TimescaleDB Hypertable 候选）。"""

    __tablename__ = "position_snapshots"
    __table_args__ = (Index("ix_position_snapshots_tenant_time", "tenant_id", "snapshot_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    credential_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_credentials.id", ondelete="CASCADE"),
        nullable=False,
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[str] = mapped_column(String(16), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    mark_price: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    liquidation_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    leverage: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    margin_used: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    snapshot_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class RiskEvent(Base, TenantMixin, TimestampMixin):
    """Lynx Shield 风控审核与熔断审计日志表。"""

    __tablename__ = "risk_events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("strategy_orders.id", ondelete="SET NULL"),
        nullable=True,
    )
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(24), nullable=False, default="reject")
    original_quantity: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    adjusted_quantity: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    notified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False, default=RiskDecision.REJECTED)
    severity: Mapped[str] = mapped_column(
        String(16), nullable=False, default=RiskEventSeverity.WARNING
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class BacktestJob(Base, TenantMixin, TimestampMixin):
    """Lynx Lab 回测与 Optuna 优化任务表。"""

    __tablename__ = "backtest_jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    initial_capital_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=BacktestStatus.QUEUED)
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    params_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    dataset_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    include_delisted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class BacktestResultRecord(Base, TenantMixin, TimestampMixin):
    """Lynx Lab 完整回测结果持久化表 (backtests)。"""

    __tablename__ = "backtests"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("backtest_jobs.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    total_return_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    annualized_return_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    max_drawdown_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    max_drawdown_duration_hours: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    sharpe_ratio: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    sortino_ratio: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    calmar_ratio: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    win_rate_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    profit_factor: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    total_trades: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_holding_hours: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    fee_ratio_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    funding_income_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    robustness_score: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    equity_curve_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    drawdown_curve_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    monthly_returns_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    trades_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    robustness_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    dataset_version: Mapped[str] = mapped_column(
        String(64), default="ds_v2_survivor_free_default", nullable=False
    )


class RadarOpportunity(Base, TenantMixin, TimestampMixin):
    """Lynx Radar 机会雷达事件表。"""

    __tablename__ = "radar_opportunities"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    opportunity_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default=RadarOpportunityType.MOMENTUM
    )
    score: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    l1_metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    l2_metrics_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RadarSnapshot(Base):
    """Lynx Radar 每分钟时序快照与事后收益归因超表 (radar_snapshots)。"""

    __tablename__ = "radar_snapshots"
    __table_args__ = (
        Index("ix_radar_snapshots_lookup", "exchange", "symbol", "captured_at"),
        Index("ix_radar_snapshots_type_time", "opportunity_type", "captured_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), primary_key=True, default=utc_now
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    opportunity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    score: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    price: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    factors_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    return_1h_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    return_4h_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    return_24h_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    outcome_evaluated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RadarEventRecord(Base):
    """Lynx Radar 状态跃迁、公告异动与风控联动事件表 (radar_events)。"""

    __tablename__ = "radar_events"
    __table_args__ = (
        Index("ix_radar_events_time", "occurred_at"),
        Index("ix_radar_events_sym_type", "symbol", "event_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False, default="spot")
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    opportunity_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    prev_score: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    new_score: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class RadarFilter(Base, TenantMixin, TimestampMixin):
    """用户自定义雷达条件树筛选器与实时提醒订阅 (radar_filters)。"""

    __tablename__ = "radar_filters"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    condition_tree_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    notify_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_matched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RadarRiskAck(Base, TenantMixin, TimestampMixin):
    """高危雷达机会（new_listing / anomaly_alert）自动交易风险告知签署记录。"""

    __tablename__ = "radar_risk_acks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    opportunity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_version: Mapped[str] = mapped_column(String(32), default="v1", nullable=False)
    acknowledged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class ExchangeAccount(Base, TenantMixin, TimestampMixin):
    """交易所 API Key 绑定账户表（每条独立随机 DEK 分字段信封加密，仅 engine 可解密）。"""

    __tablename__ = "exchange_accounts"
    __table_args__ = (
        CheckConstraint(
            "has_withdraw_permission = false",
            name="ck_exchange_accounts_no_withdraw",
        ),
        CheckConstraint(
            "env IN ('live', 'demo', 'testnet')",
            name="ck_exchange_accounts_valid_env",
        ),
        UniqueConstraint(
            "tenant_id",
            "exchange",
            "env",
            "key_fingerprint",
            name="uq_exchange_accounts_fingerprint",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False, default=ExchangeId.OKX)
    env: Mapped[str] = mapped_column(String(16), nullable=False, default=AccountEnvironment.DEMO)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    masked_api_key: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    dek_nonce_b64: Mapped[str] = mapped_column(String(64), nullable=False)
    encrypted_dek_b64: Mapped[str] = mapped_column(String(512), nullable=False)
    encrypted_key: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    encrypted_secret: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    encrypted_passphrase: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    key_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    permissions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    has_withdraw_permission: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Asset(Base, TimestampMixin):
    """跨交易所统一币种主数据表（映射 1000PEPE <-> PEPE 等计价倍数并补充 CoinGecko 标签）。"""

    __tablename__ = "assets"
    __table_args__ = (
        UniqueConstraint("canonical_symbol", name="uq_assets_canonical_symbol"),
        Index("ix_assets_coingecko_id", "coingecko_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    canonical_symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    coingecko_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    market_cap_usd: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    market_cap_rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sectors_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    symbol_aliases_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    multiplier_map_json: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Market(Base, TimestampMixin):
    """全市场交易对标准化主表（由交易所 load_markets 定时同步与变更 Diff 维护）。"""

    __tablename__ = "markets"
    __table_args__ = (
        UniqueConstraint("exchange", "symbol", name="uq_markets_exchange_symbol"),
        Index("ix_markets_exchange_status", "exchange", "status"),
        Index("ix_markets_canonical_symbol", "canonical_base"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    exchange_symbol: Mapped[str] = mapped_column(String(80), nullable=False)
    base: Mapped[str] = mapped_column(String(32), nullable=False)
    canonical_base: Mapped[str] = mapped_column(String(32), nullable=False)
    base_multiplier: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("1"), nullable=False
    )
    quote: Mapped[str] = mapped_column(String(32), nullable=False)
    settle: Mapped[str | None] = mapped_column(String(32), nullable=True)
    market_type: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    tick_size: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    step_size: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    min_amount: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    min_notional: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("0"), nullable=False
    )
    contract_size: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("1"), nullable=False
    )
    max_leverage: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    leverage_tiers_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    expiry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class OhlcvBar(Base):
    """TimescaleDB 时序 K 线超表 (hypertable 按 open_time 分区与压缩)。"""

    __tablename__ = "ohlcv"
    __table_args__ = (Index("ix_ohlcv_lookup", "exchange", "symbol", "timeframe", "open_time"),)

    exchange: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    timeframe: Mapped[str] = mapped_column(String(16), primary_key=True)
    open_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    high: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    low: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    close: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    volume: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    quote_volume: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    trades_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_closed: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class FundingRateRecord(Base):
    """TimescaleDB 资金费率历史超表。"""

    __tablename__ = "funding_rates"
    __table_args__ = (Index("ix_funding_rates_lookup", "exchange", "symbol", "funding_time"),)

    exchange: Mapped[str] = mapped_column(String(32), primary_key=True)
    symbol: Mapped[str] = mapped_column(String(64), primary_key=True)
    funding_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    funding_rate: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    mark_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    index_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)


class DownloadCheckpoint(Base, TimestampMixin):
    """历史数据下载断点续传状态表（记录已完成进度游标）。"""

    __tablename__ = "market_download_checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "exchange",
            "symbol",
            "data_type",
            "timeframe",
            name="uq_download_checkpoint_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    data_type: Mapped[str] = mapped_column(String(24), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    last_synced_ms: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    earliest_ms: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    records_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="in_progress", nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class EquitySnapshot(Base, TenantMixin):
    """实时账户/机器人/用户每分钟权益快照表（用于绘制历史收益曲线与回撤统计）。"""

    __tablename__ = "equity_snapshots"
    __table_args__ = (
        Index("ix_equity_snapshots_user_time", "tenant_id", "user_id", "snapshot_at"),
        Index("ix_equity_snapshots_scope_time", "scope", "account_id", "bot_id", "snapshot_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    scope: Mapped[str] = mapped_column(String(16), default="account", nullable=False)
    account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="CASCADE"),
        nullable=True,
    )
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    unrealized_pnl_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("0"), nullable=False
    )
    daily_pnl_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("0"), nullable=False
    )
    margin_ratio_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("0"), nullable=False
    )
    min_liq_distance_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    snapshot_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class BotOrder(Base, TenantMixin, TimestampMixin):
    """机器人运行时订单明细表 (orders)。"""

    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_bot_created", "bot_id", "created_at"),
        UniqueConstraint("client_order_id", name="uq_orders_client_order_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    client_order_id: Mapped[str] = mapped_column(String(80), nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    env: Mapped[str] = mapped_column(String(16), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False, default=OrderSide.BUY)
    order_type: Mapped[str] = mapped_column(String(24), nullable=False, default=OrderType.LIMIT)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=OrderStatus.PENDING_RISK
    )
    amount: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    filled: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    avg_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    fee: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    fee_currency: Mapped[str | None] = mapped_column(String(24), nullable=True)
    reduce_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    post_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    risk_approved: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    raw_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BotFill(Base, TenantMixin, TimestampMixin):
    """机器人逐笔成交明细表 (fills)。"""

    __tablename__ = "fills"
    __table_args__ = (Index("ix_fills_bot_executed", "bot_id", "executed_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    order_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"),
        nullable=True,
    )
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    exchange_trade_id: Mapped[str] = mapped_column(String(128), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    price: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    amount: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    fee: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    fee_currency: Mapped[str | None] = mapped_column(String(24), nullable=True)
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    funding_fee: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PositionsSnapshot(Base, TenantMixin):
    """机器人定时持仓与收益率曲线快照表 (positions_snapshots)。"""

    __tablename__ = "positions_snapshots"
    __table_args__ = (Index("ix_positions_snapshots_bot_time", "bot_id", "snapshot_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"),
        nullable=False,
    )
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    contracts: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    entry_price: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    mark_price: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    liquidation_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    leverage: Mapped[Decimal] = mapped_column(DecimalNumeric, default=Decimal("1"), nullable=False)
    unrealized_pnl: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    realized_pnl: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    total_fees: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    total_funding: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    return_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    max_drawdown_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    snapshot_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class BotEvent(Base, TenantMixin):
    """机器人状态机跃迁、对账告警、幽灵仓位与控制指令审计事件表 (bot_events)。"""

    __tablename__ = "bot_events"
    __table_args__ = (Index("ix_bot_events_bot_time", "bot_id", "occurred_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    to_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class BotLog(Base, TenantMixin):
    """机器人运行日志持久化表 (bot_logs)。"""

    __tablename__ = "bot_logs"
    __table_args__ = (Index("ix_bot_logs_bot_time", "bot_id", "logged_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"),
        nullable=False,
    )
    level: Mapped[str] = mapped_column(String(16), default="INFO", nullable=False)
    logger_name: Mapped[str] = mapped_column(String(80), default="bot_runner", nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    logged_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class AiPromptTemplate(Base, TimestampMixin):
    """AI 专家 Prompt 模板与版本管理表 (ai_prompt_templates)。"""

    __tablename__ = "ai_prompt_templates"
    __table_args__ = (
        UniqueConstraint("agent_role", "version", name="uq_ai_prompt_role_version"),
        Index("ix_ai_prompt_active", "agent_role", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    agent_role: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class AiCallRecord(Base, TenantMixin):
    """AI 模型调用消耗、耗时、成本与降级审计表 (ai_calls)。"""

    __tablename__ = "ai_calls"
    __table_args__ = (
        Index("ix_ai_calls_user_time", "user_id", "called_at"),
        Index("ix_ai_calls_provider_model", "provider", "model"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(32), default="deepseek", nullable=False)
    model: Mapped[str] = mapped_column(String(64), default="deepseek-chat", nullable=False)
    purpose: Mapped[str] = mapped_column(String(48), default="council", nullable=False)
    agent_role: Mapped[str] = mapped_column(String(48), default="", nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), default="v1", nullable=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="success", nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_usd: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    called_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class AiDecisionRecord(Base, TenantMixin):
    """AI 多专家决策全过程与事后盈亏归因表 (ai_decisions，支撑前端展示“AI 为什么这么做”)。"""

    __tablename__ = "ai_decisions"
    __table_args__ = (
        Index("ix_ai_decisions_user_time", "user_id", "decided_at"),
        Index("ix_ai_decisions_symbol", "symbol", "decided_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    bot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("bots.id", ondelete="SET NULL"),
        nullable=True,
    )
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), default="1h", nullable=False)
    regime: Mapped[str] = mapped_column(String(24), default="range", nullable=False)
    action: Mapped[str] = mapped_column(String(24), default="hold", nullable=False)
    confidence: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    summary_hash: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    input_summary_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    expert_opinions_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    final_decision_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    prompt_versions_json: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    risk_decision: Mapped[str] = mapped_column(String(24), default="advisory", nullable=False)
    risk_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)
    fallback_triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    post_trade_pnl_usdt: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class Plan(Base, TimestampMixin):
    """SaaS 订阅套餐配置表 (plans，后台可配置)。"""

    __tablename__ = "plans"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    monthly_price_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    annual_price_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    billing_cycle_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    max_active_bots: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    daily_ai_quota: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    allowed_strategy_categories: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    max_backtest_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    backtest_concurrency: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    allow_live_trading: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allow_options: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allow_arbitrage: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Subscription(Base, TenantMixin, TimestampMixin):
    """用户套餐订阅生命周期记录表 (subscriptions)。"""

    __tablename__ = "subscriptions"
    __table_args__ = (
        Index("ix_subscriptions_tenant_status", "tenant_id", "status"),
        Index("ix_subscriptions_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    plan_code: Mapped[str] = mapped_column(String(32), default="free", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    billing_cycle: Mapped[str] = mapped_column(String(16), default="monthly", nullable=False)
    starts_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    grace_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    auto_renew: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    last_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PaymentOrder(Base, TenantMixin, TimestampMixin):
    """加密货币（NOWPayments）/ Stripe 订阅支付订单表 (payment_orders)。"""

    __tablename__ = "payment_orders"
    __table_args__ = (
        Index("ix_payment_orders_user_status", "user_id", "status"),
        Index("ix_payment_orders_provider_id", "provider", "provider_payment_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    order_no: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    plan_code: Mapped[str] = mapped_column(String(32), nullable=False)
    billing_cycle: Mapped[str] = mapped_column(String(16), default="monthly", nullable=False)
    amount_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    currency: Mapped[str] = mapped_column(String(24), default="USDT", nullable=False)
    network: Mapped[str] = mapped_column(String(24), default="TRC20", nullable=False)
    provider: Mapped[str] = mapped_column(String(32), default="nowpayments", nullable=False)
    provider_payment_id: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    pay_address: Mapped[str | None] = mapped_column(String(180), nullable=True)
    checkout_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    raw_webhook_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class ProfitShareAccount(Base, TenantMixin, TimestampMixin):
    """可选盈利分成高水位线账户表 (profit_share_accounts，默认关闭)。"""

    __tablename__ = "profit_share_accounts"
    __table_args__ = (UniqueConstraint("user_id", name="uq_profit_share_user"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    share_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("20"), nullable=False
    )
    high_water_mark_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    last_settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProfitShareSettlement(Base, TenantMixin):
    """基于高水位线(HWM)的周期盈利分成结算流水表 (profit_share_settlements)。"""

    __tablename__ = "profit_share_settlements"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("profit_share_accounts.id", ondelete="CASCADE"),
        nullable=False,
    )
    previous_hwm_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    new_hwm_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    equity_snapshot_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    profit_above_hwm_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    share_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    fee_due_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="settled", nullable=False)
    settled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class ReferralConfig(Base, TimestampMixin):
    """多级邀请返佣层级比例与冻结期配置表 (referral_configs，后台可配)。"""

    __tablename__ = "referral_configs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    level: Mapped[int] = mapped_column(Integer, unique=True, nullable=False)
    rate_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    freeze_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    min_withdraw_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("20"), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ReferralCommission(Base, TenantMixin, TimestampMixin):
    """多级邀请佣金明细表 (referral_commissions)。"""

    __tablename__ = "referral_commissions"
    __table_args__ = (
        Index("ix_referral_comm_beneficiary", "beneficiary_user_id", "status"),
        UniqueConstraint("order_id", "beneficiary_user_id", "level", name="uq_comm_order_user_lvl"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    beneficiary_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    order_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("payment_orders.id", ondelete="CASCADE"),
        nullable=False,
    )
    level: Mapped[int] = mapped_column(Integer, nullable=False)
    commission_rate_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    amount_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="frozen", nullable=False)
    unlock_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CommissionWithdrawal(Base, TenantMixin, TimestampMixin):
    """代理商/邀请返佣 USDT 提现申请与后台审核表 (commission_withdrawals)。"""

    __tablename__ = "commission_withdrawals"
    __table_args__ = (Index("ix_withdrawals_user_status", "user_id", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    amount_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    network: Mapped[str] = mapped_column(String(24), default="TRC20", nullable=False)
    wallet_address: Mapped[str] = mapped_column(String(180), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tx_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


class BrokerRebateRecord(Base, TenantMixin):
    """经纪商返佣下单标记与对账流水表 (broker_rebate_records)。"""

    __tablename__ = "broker_rebate_records"
    __table_args__ = (Index("ix_broker_rebate_exchange_time", "exchange", "executed_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    broker_tag: Mapped[str] = mapped_column(String(64), nullable=False)
    bot_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    order_id: Mapped[str] = mapped_column(String(128), nullable=False)
    client_order_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    notional_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    fee_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    estimated_rebate_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class NotificationPreference(Base, TenantMixin, TimestampMixin):
    """用户按事件与通知渠道自定义的订阅规则表 (notification_preferences)。"""

    __tablename__ = "notification_preferences"
    __table_args__ = (
        UniqueConstraint("user_id", "event_type", "channel", name="uq_notif_pref_user_evt_ch"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    target_config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=60, nullable=False)


class TelegramBinding(Base, TenantMixin, TimestampMixin):
    """Telegram Bot 用户绑定与交互指令二次确认状态表 (telegram_bindings)。"""

    __tablename__ = "telegram_bindings"
    __table_args__ = (UniqueConstraint("user_id", name="uq_tg_binding_user"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    chat_id: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    username: Mapped[str | None] = mapped_column(String(80), nullable=True)
    bind_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    pending_confirm_cmd: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class NotificationRecord(Base, TenantMixin):
    """多渠道通知送达与站内信持久化表 (notifications，支持同类通知合并计数)。"""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("ix_notifications_user_time", "user_id", "sent_at"),
        Index("ix_notifications_dedup", "user_id", "dedup_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    merged_count: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="sent", nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sent_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class TerminalOrderRecord(Base, TenantMixin, TimestampMixin):
    """Lynx Terminal 智能交易终端委托单表（支持多账户拆分与 TP/SL 拖拽修改）。"""

    __tablename__ = "terminal_orders"
    __table_args__ = (
        Index("ix_terminal_orders_user_status", "user_id", "status"),
        UniqueConstraint("client_order_id", name="uq_terminal_orders_cid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="CASCADE"), nullable=False
    )
    split_group_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    client_order_id: Mapped[str] = mapped_column(String(80), nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    env: Mapped[str] = mapped_column(String(16), nullable=False)
    market_type: Mapped[str] = mapped_column(String(24), default="linear_perp", nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    order_type: Mapped[str] = mapped_column(String(24), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    tp1_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    tp1_ratio_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("100"), nullable=False
    )
    tp2_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    tp2_ratio_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    trailing_stop_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    sl_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    estimated_liq_price: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    estimated_margin_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    max_loss_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    leverage: Mapped[Decimal] = mapped_column(DecimalNumeric, default=Decimal("1"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="open", nullable=False)
    risk_decision: Mapped[str] = mapped_column(String(24), default="approved", nullable=False)
    risk_reason: Mapped[str] = mapped_column(String(300), default="", nullable=False)


class GuardRule(Base, TenantMixin, TimestampMixin):
    """Lynx Guard 仓位守护规则表（按交易所/币种/方向/全局默认匹配）。"""

    __tablename__ = "guard_rules"
    __table_args__ = (Index("ix_guard_rules_user_enabled", "user_id", "enabled"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    exchange: Mapped[str | None] = mapped_column(String(32), nullable=True)
    symbol: Mapped[str | None] = mapped_column(String(64), nullable=True)
    direction: Mapped[str] = mapped_column(String(16), default="both", nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    sl_mode: Mapped[str] = mapped_column(String(24), default="fixed_pct", nullable=False)
    sl_value: Mapped[Decimal] = mapped_column(DecimalNumeric, default=Decimal("3"), nullable=False)
    tp_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    trailing_tp_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    breakeven_trigger_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    liq_alert_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("8"), nullable=False
    )
    liq_auto_reduce_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class GuardEvent(Base, TenantMixin):
    """Lynx Guard 自动接管与守护事件审计日志表。"""

    __tablename__ = "guard_events"
    __table_args__ = (Index("ix_guard_events_user_time", "user_id", "triggered_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("guard_rules.id", ondelete="SET NULL"), nullable=True
    )
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    action_type: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="info", nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class AutomationRule(Base, TenantMixin, TimestampMixin):
    """IF -> THEN 条件自动化引擎规则表。"""

    __tablename__ = "automation_rules"
    __table_args__ = (Index("ix_automation_rules_user_enabled", "user_id", "enabled"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    condition_tree_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    action_type: Mapped[str] = mapped_column(String(48), nullable=False)
    action_params_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    last_triggered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class AutomationLog(Base, TenantMixin):
    """IF -> THEN 条件自动化执行记录表。"""

    __tablename__ = "automation_logs"
    __table_args__ = (Index("ix_automation_logs_rule_time", "rule_id", "executed_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("automation_rules.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    risk_decision: Mapped[str] = mapped_column(String(24), default="not_required", nullable=False)
    matched_snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    action_result_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class MacroEvent(Base, TimestampMixin):
    """宏观经济事件日历表（CPI / FOMC / 非农等，后台可编辑及外部同步）。"""

    __tablename__ = "macro_events"
    __table_args__ = (Index("ix_macro_events_time", "event_time_utc"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(48), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    country: Mapped[str] = mapped_column(String(16), default="US", nullable=False)
    impact_level: Mapped[str] = mapped_column(String(16), default="high", nullable=False)
    event_time_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    forecast: Mapped[str | None] = mapped_column(String(40), nullable=True)
    previous: Mapped[str | None] = mapped_column(String(40), nullable=True)
    actual: Mapped[str | None] = mapped_column(String(40), nullable=True)
    source: Mapped[str] = mapped_column(String(48), default="admin", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class WebPushSubscription(Base, TenantMixin, TimestampMixin):
    """PWA 浏览器 Web Push (VAPID) 订阅凭证表。"""

    __tablename__ = "web_push_subscriptions"
    __table_args__ = (UniqueConstraint("endpoint", name="uq_web_push_endpoint"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    endpoint: Mapped[str] = mapped_column(String(600), nullable=False)
    p256dh: Mapped[str] = mapped_column(String(256), nullable=False)
    auth: Mapped[str] = mapped_column(String(128), nullable=False)
    user_agent: Mapped[str] = mapped_column(String(255), default="", nullable=False)


class HubStrategyListing(Base, TimestampMixin):
    """Lynx Hub 策略社区商品表（系统强制从实盘/模拟盘真实流水计算业绩，严禁手工篡改）。"""

    __tablename__ = "hub_strategy_listings"
    __table_args__ = (Index("ix_hub_listings_env_roi", "verified_env", "verified_roi_pct"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    creator_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    bot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("bots.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    strategy_code: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    summary: Mapped[str] = mapped_column(String(600), default="", nullable=False)
    hide_params: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    monthly_price_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    creator_share_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("70"), nullable=False
    )
    verified_env: Mapped[str] = mapped_column(String(16), default="demo", nullable=False)
    verified_roi_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    verified_sharpe: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    verified_max_drawdown_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    verified_running_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    followers_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_rating: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)


class HubStrategySubscription(Base, TenantMixin, TimestampMixin):
    """Lynx Hub 策略订阅关系表。"""

    __tablename__ = "hub_strategy_subscriptions"
    __table_args__ = (UniqueConstraint("user_id", "listing_id", name="uq_hub_sub_user_listing"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    listing_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("hub_strategy_listings.id", ondelete="CASCADE"), nullable=False
    )
    price_paid_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    creator_payout_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    platform_fee_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CopyFollowConfig(Base, TenantMixin, TimestampMixin):
    """Lynx Hub 实盘跟单配置表（严格经由跟单者 LynxShield 校验并受最大回撤熔断保护）。"""

    __tablename__ = "copy_follow_configs"
    __table_args__ = (
        UniqueConstraint("user_id", "listing_id", name="uq_copy_follow_user_listing"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    listing_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("hub_strategy_listings.id", ondelete="CASCADE"), nullable=False
    )
    leader_user_id: Mapped[uuid.UUID] = mapped_column(index=True, nullable=False)
    exchange_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="CASCADE"), nullable=False
    )
    copy_ratio: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("0.5"), nullable=False
    )
    max_per_trade_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("500"), nullable=False
    )
    max_drawdown_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("10"), nullable=False
    )
    peak_equity_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("1000"), nullable=False
    )
    current_drawdown_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)


class HubReview(Base, TenantMixin, TimestampMixin):
    """Lynx Hub 策略与带单员评分评论表。"""

    __tablename__ = "hub_reviews"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    listing_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("hub_strategy_listings.id", ondelete="CASCADE"), index=True, nullable=False
    )
    rating: Mapped[int] = mapped_column(Integer, nullable=False)
    comment: Mapped[str] = mapped_column(String(500), default="", nullable=False)


class TradingCompetition(Base, TimestampMixin):
    """Lynx Hub 模拟交易大赛定义表（基于交易所官方模拟盘）。"""

    __tablename__ = "trading_competitions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    rules_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    prizes_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    allowed_exchanges_json: Mapped[list[str]] = mapped_column(
        JSON, default=lambda: ["okx", "binance"], nullable=False
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)


class CompetitionEntry(Base, TenantMixin, TimestampMixin):
    """模拟交易大赛参赛记录与实时排名表。"""

    __tablename__ = "competition_entries"
    __table_args__ = (
        UniqueConstraint("competition_id", "user_id", name="uq_comp_entry_comp_user"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    competition_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("trading_competitions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    exchange_account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="CASCADE"), nullable=False
    )
    initial_equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    current_equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    roi_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    max_drawdown_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, default=ZERO, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    disqualified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    disqualify_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)


class HubAntiCheatFlag(Base, TimestampMixin):
    """Lynx Hub 防作弊检测记录表（刷业绩、同人多账号互相跟单等）。"""

    __tablename__ = "hub_anti_cheat_flags"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    target_user_id: Mapped[uuid.UUID] = mapped_column(index=True, nullable=False)
    flag_type: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="high", nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class AiBriefing(Base, TenantMixin):
    """AI 早报/晚报生成与多渠道投递档案表。"""

    __tablename__ = "ai_briefings"
    __table_args__ = (Index("ix_ai_briefings_user_time", "user_id", "generated_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    summary_md: Mapped[str] = mapped_column(Text, nullable=False)
    radar_highlights_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    personal_perf_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    delivered_channels_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class VisualStrategyBlueprint(Base, TenantMixin, TimestampMixin):
    """可视化积木策略蓝图表（积木块 + 编译后策略 JSON + 一键回测绑定）。"""

    __tablename__ = "visual_strategy_blueprints"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    blocks_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    compiled_config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    last_backtest_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)


class PlatformApiKey(Base, TenantMixin, TimestampMixin):
    """对外开放 API 平台级凭证表（按作用域与独立限流控制，HMAC 签名验证）。"""

    __tablename__ = "platform_api_keys"
    __table_args__ = (UniqueConstraint("key_id", name="uq_platform_api_keys_key_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    secret_envelope_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    scopes_json: Mapped[list[str]] = mapped_column(
        JSON, default=lambda: ["readonly"], nullable=False
    )
    rate_limit_per_min: Mapped[int] = mapped_column(Integer, default=120, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TradeJournalEntry(Base, TenantMixin, TimestampMixin):
    """交易日记明细表（关联成交记录，支持备注、标签与复盘截图）。"""

    __tablename__ = "trade_journal_entries"
    __table_args__ = (Index("ix_trade_journal_user_time", "user_id", "executed_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    fill_ref_id: Mapped[str] = mapped_column(String(120), nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    tags_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    screenshot_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    executed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class EarnSchemeConfig(Base, TimestampMixin):
    """8 大全谱系赚U方案配置表（与 trading_modes 向后兼容，强制日/总熔断与 L4 冷静期下限）。"""

    __tablename__ = "earn_scheme_configs"
    __table_args__ = (
        CheckConstraint(
            "is_circuit_breaker_enabled = true",
            name="es_circuit_breakers_always_enabled",
        ),
        CheckConstraint(
            "CAST(daily_loss_limit_pct AS NUMERIC) > 0 AND "
            "CAST(max_drawdown_limit_pct AS NUMERIC) > 0",
            name="es_positive_circuit_breaker_thresholds",
        ),
        CheckConstraint("min_cooldown_days >= 3", name="es_min_cooldown_3_days"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    scheme_code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    tier_label: Mapped[str] = mapped_column(String(16), nullable=False)
    label_zh: Mapped[str] = mapped_column(String(80), nullable=False)
    base_trading_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    max_leverage: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    risk_per_trade_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    daily_loss_limit_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    max_drawdown_limit_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    max_symbol_weight_pct: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    max_net_exposure_deviation_pct: Mapped[Decimal | None] = mapped_column(
        DecimalNumeric, nullable=True
    )
    min_liquidation_distance_pct: Mapped[Decimal | None] = mapped_column(
        DecimalNumeric, nullable=True
    )
    min_equity_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("20"), nullable=False
    )
    max_equity_usdt: Mapped[Decimal | None] = mapped_column(DecimalNumeric, nullable=True)
    default_cooldown_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    min_cooldown_days: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    monthly_topup_limit: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    monthly_topup_max_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("10"), nullable=False
    )
    default_sweep_multiplier: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("2"), nullable=False
    )
    default_lockbox_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("25"), nullable=False
    )
    allowed_strategies_json: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    is_circuit_breaker_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    enabled_by_default: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    requires_risk_disclosure: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    risk_sources_zh: Mapped[str] = mapped_column(Text, default="", nullable=False)
    drawdown_boundary_zh: Mapped[str] = mapped_column(Text, default="", nullable=False)


class Vault(Base, TenantMixin, TimestampMixin):
    """隔离资金仓主表（支持交易所子账户物理划转与平台严格额度隔离，内嵌只进不出利润保险箱）。"""

    __tablename__ = "vaults"
    __table_args__ = (
        CheckConstraint(
            "CAST(lockbox_pct AS NUMERIC) >= 0 AND CAST(lockbox_pct AS NUMERIC) <= 80",
            name="vault_lockbox_pct_range",
        ),
        CheckConstraint(
            "CAST(lockbox_locked_usdt AS NUMERIC) >= 0",
            name="vault_lockbox_non_negative",
        ),
        CheckConstraint(
            "CAST(sweep_multiplier AS NUMERIC) >= 1.5 AND "
            "CAST(sweep_multiplier AS NUMERIC) <= 5",
            name="vault_sweep_multiplier_range",
        ),
        CheckConstraint(
            "CAST(barbell_rocket_ratio_pct AS NUMERIC) >= 5 AND "
            "CAST(barbell_rocket_ratio_pct AS NUMERIC) <= 25",
            name="vault_barbell_ratio_range",
        ),
        CheckConstraint("cooldown_days >= 3", name="vault_min_cooldown_3_days"),
        Index("ix_vaults_user_scheme", "user_id", "scheme_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    exchange_account_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exchange_accounts.id", ondelete="SET NULL"),
        nullable=True,
    )
    parent_vault_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("vaults.id", ondelete="SET NULL"),
        nullable=True,
    )
    scheme_code: Mapped[str] = mapped_column(String(48), nullable=False)
    isolation_mode: Mapped[str] = mapped_column(
        String(32), default="platform_quota", nullable=False
    )
    subaccount_uid: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    initial_principal_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    current_equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    peak_equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    daily_start_equity_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    daily_pnl_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    available_budget_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    realized_profit_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    lockbox_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("25"), nullable=False
    )
    lockbox_locked_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    sweep_multiplier: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("2"), nullable=False
    )
    total_swept_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    barbell_rocket_ratio_pct: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("10"), nullable=False
    )
    safety_cushion_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    safety_cushion_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    safety_cushion_profit_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    cooldown_days: Mapped[int] = mapped_column(Integer, default=7, nullable=False)
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    topup_month: Mapped[str] = mapped_column(String(7), default="", nullable=False)
    topup_count_month: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    topup_amount_month_usdt: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=ZERO, nullable=False
    )
    risk_acknowledged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    ai_persona: Mapped[str | None] = mapped_column(String(48), nullable=True)
    autopilot_max_dd_pct: Mapped[Decimal | None] = mapped_column(
        DecimalNumeric, nullable=True
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class VaultLedgerEntry(Base, TenantMixin):
    """资金仓账本流水表（记录入金、盈利抽离、只进不出保险箱锁定、杠铃再平衡与冷静期触发）。"""

    __tablename__ = "vault_ledger_entries"
    __table_args__ = (
        UniqueConstraint("vault_id", "idempotency_key", name="uq_vault_ledger_idem"),
        Index("ix_vault_ledger_vault_time", "vault_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    vault_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vaults.id", ondelete="CASCADE"), nullable=False
    )
    entry_type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    balance_after_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    lockbox_after_usdt: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class SymbolLineageMapping(Base, TimestampMixin):
    """已下架币种、合约改名与合并映射表（用于回测消除幸存者偏差）。"""

    __tablename__ = "symbol_lineage_mappings"
    __table_args__ = (
        UniqueConstraint("exchange", "legacy_symbol", name="uq_lineage_ex_legacy"),
        Index("ix_lineage_canonical_status", "canonical_symbol", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    legacy_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    canonical_symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    lineage_type: Mapped[str] = mapped_column(
        String(24), nullable=False
    )  # delisted | renamed | merged | multiplier
    status: Mapped[str] = mapped_column(String(24), default="delisted", nullable=False)
    conversion_ratio: Mapped[Decimal] = mapped_column(
        DecimalNumeric, default=Decimal("1"), nullable=False
    )
    listed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delisted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)


class DatahubDatasetVersion(Base, TimestampMixin):
    """DataHub 数据集版本快照表（保证回测防幸存者偏差与结果可复现）。"""

    __tablename__ = "datahub_datasets"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    dataset_version: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    exchange: Mapped[str] = mapped_column(String(32), default="multi", nullable=False)
    includes_delisted: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    symbols_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bars_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    black_swan_packs_json: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    checksum: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class DataCollectorHealth(Base, TimestampMixin):
    """DataHub 外部数据源采集器健康状态、限频与熔断监控表。"""

    __tablename__ = "data_collector_health"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    collector_name: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="idle", nullable=False)
    requires_key: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_key: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    circuit_open: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    records_ingested: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class DataQualityEvent(Base):
    """DataHub 缺口检测补齐、异常插针清洗与 Parquet 冷归档事件表。"""

    __tablename__ = "data_quality_events"
    __table_args__ = (Index("ix_dq_events_sym_time", "exchange", "symbol", "detected_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    exchange: Mapped[str] = mapped_column(String(32), nullable=False)
    symbol: Mapped[str] = mapped_column(String(64), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    records_affected: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class ExternalMetricPoint(Base):
    """外部数据源归一化指标存储（CoinGecko / DefiLlama / Fear&Greed / FRED / 链上流等）。"""

    __tablename__ = "external_metric_points"
    __table_args__ = (
        Index("ix_ext_metrics_lookup", "source", "metric_key", "observed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source: Mapped[str] = mapped_column(String(48), nullable=False)
    metric_key: Mapped[str] = mapped_column(String(80), nullable=False)
    symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    value: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class SyntheticPanoramicIndex(Base):
    """内置合成全景指标快照表（等权指数 / 山寨季指数 / 资金费率热力 / 25D Skew / VRP）。"""

    __tablename__ = "synthetic_panoramic_indices"
    __table_args__ = (Index("ix_syn_panoramic_time", "computed_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    equal_weight_index: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    altcoin_season_index: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    global_weighted_funding_heat: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    opt_25d_skew: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    opt_term_structure_iv_diff: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    opt_vrp: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    components_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class MacroEventImpactStat(Base, TimestampMixin):
    """宏观事件（FOMC / CPI / 非农）发布前后 1h / 4h / 24h 历史振幅与方向分布统计表。"""

    __tablename__ = "macro_event_impact_stats"
    __table_args__ = (
        UniqueConstraint("event_code", "asset_symbol", "window_label", name="uq_macro_impact_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_code: Mapped[str] = mapped_column(String(32), nullable=False)
    asset_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    window_label: Mapped[str] = mapped_column(String(8), nullable=False)  # 1h | 4h | 24h
    sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    avg_abs_move_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    max_move_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    up_probability_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class BlackSwanScenario(Base, TimestampMixin):
    """内置 5 大标准黑天鹅事件回放数据包（312 / 519 / LUNA / FTX / 日元套息闪崩）。"""

    __tablename__ = "black_swan_scenarios"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(48), unique=True, nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    event_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    btc_shock_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    eth_shock_pct: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    funding_rate_shock: Mapped[Decimal] = mapped_column(DecimalNumeric, nullable=False)
    delisted_symbols_json: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    bars_sample_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    summary_zh: Mapped[str] = mapped_column(Text, default="", nullable=False)


class BotDraft(Base, TenantMixin, TimestampMixin):
    """机器人创建向导草稿持久化表（防止刷新/切换页面/断网丢失配置）。"""

    __tablename__ = "bot_drafts"
    __table_args__ = (UniqueConstraint("user_id", "draft_key", name="uq_bot_draft_user_key"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    draft_key: Mapped[str] = mapped_column(String(64), default="create_wizard", nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
