"""AlphaLynx · 灵犀 统一配置管理（基于 Pydantic v2 BaseSettings）。"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局环境变量配置，所有敏感字段均使用 SecretStr 防止意外打印。"""

    model_config = SettingsConfigDict(
        env_prefix="ALPHALYNX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- 基础运行环境 ---
    env: Literal["development", "staging", "production"] = "development"
    service_name: str = "alphalynx-shared"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    debug: bool = False
    api_host: str = "0.0.0.0"  # noqa: S104 监听地址可通过环境变量覆盖
    api_port: int = 8000

    # --- 数据库（PostgreSQL 16 + TimescaleDB）---
    database_url: str = (
        "postgresql+asyncpg://alphalynx_app:change_me_app_password@localhost:5432/alphalynx"
    )
    database_admin_url: str = (
        "postgresql+asyncpg://alphalynx_admin:change_me_admin_password@localhost:5432/alphalynx"
    )
    db_pool_size: int = Field(default=20, ge=1, le=200)
    db_max_overflow: int = Field(default=10, ge=0, le=200)

    # --- Redis 7 ---
    redis_url: str = "redis://localhost:6379/0"
    redis_stream_maxlen: int = Field(default=50000, ge=1000)

    # --- Centrifugo 实时推送网关 ---
    centrifugo_api_url: str = "http://localhost:8001/api"
    centrifugo_api_key: SecretStr = SecretStr("change_me_centrifugo_api_key")
    centrifugo_token_hmac_secret: SecretStr = SecretStr(
        "change_me_centrifugo_jwt_secret_at_least_32_bytes"
    )

    # --- 密钥管理与信封加密（AES-256-GCM）---
    kms_provider: Literal["env", "local_file", "vault"] = "local_file"
    kms_master_key_b64: SecretStr = SecretStr("")
    kms_keyring_json: SecretStr = SecretStr("")
    kms_local_key_path: Path = Path("./deploy/secrets/dev_master.key")
    vault_addr: str = "http://localhost:8200"
    vault_token: SecretStr = SecretStr("")
    vault_key_path: str = "secret/data/alphalynx/master_key"
    kms_key_id: str = "v1"
    key_fingerprint_pepper: SecretStr = SecretStr("change_me_fingerprint_pepper_at_least_32_bytes")

    # --- HTTP 安全防护 ---
    max_request_body_bytes: int = Field(default=2 * 1024 * 1024, ge=4096, le=32 * 1024 * 1024)
    security_hsts_enabled: bool = False
    admin_ip_allowlist: list[str] = Field(default_factory=list)
    trusted_proxy_hops: int = Field(default=1, ge=0, le=10)
    admin_require_2fa: bool = False
    admin_2fa_session_ttl_seconds: int = Field(default=7200, ge=60, le=86400)
    cors_allow_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:3000",
            "http://localhost:3001",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:3001",
            "https://app.dddzyw.com",
            "https://admin.dddzyw.com",
            "https://dddzyw.com",
        ]
    )

    # --- 认证与 JWT ---
    jwt_secret_key: SecretStr = SecretStr("change_me_jwt_secret_key_at_least_32_bytes")
    jwt_access_token_expire_minutes: int = Field(default=15, ge=5)
    jwt_refresh_token_expire_days: int = Field(default=30, ge=1)
    login_max_failed_attempts: int = Field(default=5, ge=1, le=20)
    login_lockout_minutes: int = Field(default=15, ge=1, le=1440)

    # --- Google OAuth 预留配置 ---
    google_oauth_client_id: str = ""
    google_oauth_client_secret: SecretStr = SecretStr("")
    google_oauth_redirect_uri: str = "http://localhost:3000/auth/google/callback"

    # --- 外部调用韧性 ---
    exchange_http_timeout_seconds: float = Field(default=10.0, gt=0.0)
    exchange_max_retries: int = Field(default=3, ge=0, le=10)
    circuit_breaker_failure_threshold: int = Field(default=5, ge=1)
    circuit_breaker_recovery_seconds: float = Field(default=30.0, gt=0.0)
    private_reconcile_interval_seconds: int = Field(default=60, ge=10)
    platform_egress_ips: list[str] = Field(default_factory=lambda: ["203.0.113.10", "203.0.113.11"])

    # --- AI（默认 DeepSeek + 多模型扩展）---
    ai_provider: str = "deepseek"
    deepseek_api_key: SecretStr = SecretStr("")
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_model: str = "deepseek-chat"
    ai_timeout_seconds: float = Field(default=20.0, gt=0.0)
    qwen_api_key: SecretStr = SecretStr("")
    qwen_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    glm_api_key: SecretStr = SecretStr("")
    kimi_api_key: SecretStr = SecretStr("")
    minimax_api_key: SecretStr = SecretStr("")
    siliconflow_api_key: SecretStr = SecretStr("")
    hunyuan_secret_id: str = ""
    hunyuan_secret_key: SecretStr = SecretStr("")
    baidu_api_key: SecretStr = SecretStr("")
    mimo_api_key: SecretStr = SecretStr("")
    mimo_base_url: str = "https://token-plan-cn.xiaomimimo.com/v1"
    agnes_api_key: SecretStr = SecretStr("")
    nvidia_api_key: SecretStr = SecretStr("")
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")
    cohere_api_key: SecretStr = SecretStr("")
    together_api_key: SecretStr = SecretStr("")
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "qwen3.5"

    # --- 商业化：经纪商返佣 Tag、支付网关与通知 ---
    okx_broker_tag: str = "alphalynx"
    binance_broker_id: str = "ALPHALYNX"
    nowpayments_api_key: SecretStr = SecretStr("")
    nowpayments_ipn_secret: SecretStr = SecretStr("")
    nowpayments_api_base: str = "https://api.nowpayments.io/v1"
    stripe_api_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    payment_sandbox_stub_enabled: bool = False
    subscription_grace_days: int = Field(default=3, ge=1, le=30)
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_webhook_secret: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    telegram_group_id: str = ""
    feishu_app_id: str = ""
    feishu_app_secret: SecretStr = SecretStr("")
    feishu_webhook_url: str = ""
    resend_api_key: SecretStr = SecretStr("")
    email_from: str = "noreply@alphalynx.ai"
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_use_ssl: bool = True
    smtp_from_name: str = "auto"

    # --- 监控与公网穿透 ---
    sentry_dsn: str = ""
    metrics_enabled: bool = True
    cloudflare_account_id: str = ""
    cloudflare_api_token: SecretStr = SecretStr("")
    cloudflare_tunnel_domain: str = ""

    # --- DataHub 2.0 外部数据源与 Parquet 冷归档（未配付费 Key 时自动优雅跳过）---
    coingecko_api_key: SecretStr = SecretStr("")
    coinmarketcap_api_key: SecretStr = SecretStr("")
    coinpaprika_api_key: SecretStr = SecretStr("")
    cryptopanic_api_key: SecretStr = SecretStr("")
    fred_api_key: SecretStr = SecretStr("")
    twelvedata_api_key: SecretStr = SecretStr("")
    alphavantage_api_key: SecretStr = SecretStr("")
    finnhub_api_key: SecretStr = SecretStr("")
    polygon_api_key: SecretStr = SecretStr("")
    alpaca_api_key: SecretStr = SecretStr("")
    alpaca_api_secret: SecretStr = SecretStr("")
    tokenomist_api_key: SecretStr = SecretStr("")
    coinglass_api_key: SecretStr = SecretStr("")
    cryptoquant_api_key: SecretStr = SecretStr("")
    glassnode_api_key: SecretStr = SecretStr("")
    etherscan_api_key: SecretStr = SecretStr("")
    solscan_api_key: SecretStr = SecretStr("")
    oklink_api_key: SecretStr = SecretStr("")
    dune_api_key: SecretStr = SecretStr("")
    datahub_s3_bucket: str = ""
    datahub_s3_endpoint: str = ""
    datahub_s3_access_key: SecretStr = SecretStr("")
    datahub_s3_secret_key: SecretStr = SecretStr("")
    datahub_parquet_local_dir: str = "./deploy/datahub_archive"

    @field_validator("kms_provider")
    @classmethod
    def validate_kms_in_production(cls, value: str, info: object) -> str:
        """生产环境禁止使用本地开发密钥文件。"""
        data = getattr(info, "data", {})
        if data.get("env") == "production" and value == "local_file":
            raise ValueError("生产环境禁止使用 local_file 作为 KMS 主密钥来源，请配置 vault 或 env")
        return value

    @model_validator(mode="after")
    def validate_production_secrets(self) -> "Settings":
        """生产环境禁止保留默认占位密钥或过短 HMAC 密钥。"""
        if self.env != "production":
            return self
        secret_checks = {
            "jwt_secret_key": self.jwt_secret_key.get_secret_value(),
            "centrifugo_token_hmac_secret": self.centrifugo_token_hmac_secret.get_secret_value(),
            "key_fingerprint_pepper": self.key_fingerprint_pepper.get_secret_value(),
        }
        for name, val in secret_checks.items():
            if not val or val.startswith("change_me_") or len(val) < 32:
                raise ValueError(
                    f"生产环境必须配置高强度 {name}（至少 32 字符且不能使用默认占位值）"
                )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """获取缓存后的全局配置实例。"""
    return Settings()
