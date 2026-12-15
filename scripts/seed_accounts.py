"""Idempotent bootstrap script for initial demo admin/trader accounts (reads credentials from environment variables)."""

import asyncio
import os
import uuid

from alphalynx_api.billing.entitlements import ensure_default_plans_seeded
from alphalynx_api.billing.referrals import ensure_referral_configs_seeded
from alphalynx_api.rbac import ensure_system_roles_seeded
from alphalynx_api.routes.trading import ensure_trading_modes_seeded
from alphalynx_api.security.passwords import hash_password
from alphalynx_shared.config import get_settings
from alphalynx_shared.crypto.envelope import (
    EnvelopeCipher,
    ExchangeSecretPayload,
    build_credential_aad,
    compute_key_fingerprint,
    mask_api_key,
)
from alphalynx_shared.crypto.kms import build_master_key_provider
from alphalynx_shared.db.base import create_async_db_engine, create_session_factory
from alphalynx_shared.db.models import (
    ExchangeAccount,
    NotificationPreference,
    Subscription,
    TelegramBinding,
    Tenant,
    User,
    UserRole,
)
from alphalynx_shared.enums import RoleCode
from alphalynx_shared.types import utc_now
from sqlalchemy import select


async def seed_all() -> None:
    settings = get_settings()
    engine = create_async_db_engine(settings.database_admin_url)
    session_factory = create_session_factory(engine)
    kms = build_master_key_provider(settings)
    cipher = EnvelopeCipher(kms)
    pepper = settings.key_fingerprint_pepper.get_secret_value()

    admin_email = os.getenv("ALPHALYNX_SEED_ADMIN_EMAIL", "admin@alphalynx.ai").strip()
    admin_password = os.getenv("ALPHALYNX_SEED_ADMIN_PASSWORD", "ChangeMeAdmin2026!")
    trader_email = os.getenv("ALPHALYNX_SEED_TRADER_EMAIL", "trader@alphalynx.ai").strip()
    trader_password = os.getenv("ALPHALYNX_SEED_TRADER_PASSWORD", "ChangeMeTrader2026!")

    try:
        async with session_factory() as session:
            role_map = await ensure_system_roles_seeded(session)
            await ensure_default_plans_seeded(session)
            await ensure_referral_configs_seeded(session)
            await ensure_trading_modes_seeded(session)

            admin_user = await session.scalar(select(User).where(User.email == admin_email))
            if admin_user is None:
                admin_tenant = Tenant(
                    name="AlphaLynx Admin HQ",
                    slug="alphalynx-admin",
                    plan_tier="team",
                    brand_name="AlphaLynx · 灵犀",
                )
                session.add(admin_tenant)
                await session.flush()

                admin_user = User(
                    tenant_id=admin_tenant.id,
                    email=admin_email,
                    display_name="AlphaLynx Admin",
                    password_hash=hash_password(admin_password),
                    is_active=True,
                    email_verified=True,
                    totp_enabled=False,
                )
                session.add(admin_user)
                await session.flush()
                session.add(
                    UserRole(
                        tenant_id=admin_tenant.id,
                        user_id=admin_user.id,
                        role_id=role_map[RoleCode.SUPER_ADMIN].id,
                    )
                )
                session.add(
                    Subscription(
                        tenant_id=admin_tenant.id,
                        user_id=admin_user.id,
                        plan_code="team",
                        status="active",
                        billing_cycle="annual",
                        starts_at=utc_now(),
                    )
                )

            trader_user = await session.scalar(select(User).where(User.email == trader_email))
            if trader_user is None:
                trader_tenant = Tenant(
                    name="AlphaLynx Demo Workspace",
                    slug="alphalynx-trader",
                    plan_tier="elite",
                    brand_name="AlphaLynx · 灵犀",
                )
                session.add(trader_tenant)
                await session.flush()

                trader_user = User(
                    tenant_id=trader_tenant.id,
                    email=trader_email,
                    display_name="Demo Trader",
                    password_hash=hash_password(trader_password),
                    is_active=True,
                    email_verified=True,
                    totp_enabled=False,
                )
                session.add(trader_user)
                await session.flush()
                session.add(
                    UserRole(
                        tenant_id=trader_tenant.id,
                        user_id=trader_user.id,
                        role_id=role_map[RoleCode.USER].id,
                    )
                )
                session.add(
                    Subscription(
                        tenant_id=trader_tenant.id,
                        user_id=trader_user.id,
                        plan_code="elite",
                        status="active",
                        billing_cycle="annual",
                        starts_at=utc_now(),
                    )
                )

            await session.flush()

            # Optional exchange testnet bindings supplied via environment variables only.
            env_accounts: list[tuple[str, str, str, str, str, str | None]] = []
            for ex, env_name, prefix in (
                ("okx", "demo", "ALPHALYNX_SEED_OKX_DEMO"),
                ("binance", "testnet", "ALPHALYNX_SEED_BINANCE_TESTNET"),
                ("bybit", "testnet", "ALPHALYNX_SEED_BYBIT_TESTNET"),
            ):
                k = os.getenv(f"{prefix}_KEY", "").strip()
                s = os.getenv(f"{prefix}_SECRET", "").strip()
                p = os.getenv(f"{prefix}_PASSPHRASE", "").strip() or None
                if k and s:
                    env_accounts.append((ex, env_name, f"{ex.upper()} {env_name.title()}", k, s, p))

            for target_user in (trader_user, admin_user):
                for ex, env_name, label, key, secret, passphrase in env_accounts:
                    fp = compute_key_fingerprint(
                        exchange=ex, environment=env_name, api_key=key, pepper=pepper
                    )
                    existing_acc = await session.scalar(
                        select(ExchangeAccount).where(
                            ExchangeAccount.tenant_id == target_user.tenant_id,
                            ExchangeAccount.user_id == target_user.id,
                            ExchangeAccount.exchange == ex,
                            ExchangeAccount.env == env_name,
                            ExchangeAccount.key_fingerprint == fp,
                        )
                    )
                    if existing_acc is None:
                        acc_id = uuid.uuid4()
                        aad = build_credential_aad(
                            tenant_id=str(target_user.tenant_id),
                            user_id=str(target_user.id),
                            credential_id=str(acc_id),
                        )
                        enc = await cipher.encrypt_account_fields(
                            ExchangeSecretPayload(
                                api_key=key,
                                api_secret=secret,
                                passphrase=passphrase,
                            ),
                            aad=aad,
                        )
                        session.add(
                            ExchangeAccount(
                                id=acc_id,
                                tenant_id=target_user.tenant_id,
                                user_id=target_user.id,
                                exchange=ex,
                                env=env_name,
                                label=label,
                                masked_api_key=mask_api_key(key),
                                key_id=enc.key_id,
                                dek_nonce_b64=enc.dek_nonce_b64,
                                encrypted_dek_b64=enc.encrypted_dek_b64,
                                encrypted_key=enc.encrypted_key.model_dump(),
                                encrypted_secret=enc.encrypted_secret.model_dump(),
                                encrypted_passphrase=(
                                    enc.encrypted_passphrase.model_dump()
                                    if enc.encrypted_passphrase is not None
                                    else None
                                ),
                                key_fingerprint=fp,
                                permissions={"read": True, "trade": True, "withdraw": False},
                                has_withdraw_permission=False,
                                status="active",
                                last_checked_at=utc_now(),
                            )
                        )

                tg_chat_id = os.getenv("ALPHALYNX_TELEGRAM_CHAT_ID", "").strip()
                if tg_chat_id:
                    tg_bind = await session.scalar(
                        select(TelegramBinding).where(TelegramBinding.user_id == target_user.id)
                    )
                    if tg_bind is None:
                        session.add(
                            TelegramBinding(
                                tenant_id=target_user.tenant_id,
                                user_id=target_user.id,
                                chat_id=tg_chat_id,
                                username=os.getenv("ALPHALYNX_TELEGRAM_BOT_USERNAME", "alphalynx_bot"),
                                bind_code=f"ALX_{str(target_user.id)[:8].upper()}",
                                is_verified=True,
                            )
                        )

                if settings.feishu_webhook_url:
                    exists_pref = await session.scalar(
                        select(NotificationPreference).where(
                            NotificationPreference.user_id == target_user.id,
                            NotificationPreference.event_type == "trade_fill",
                            NotificationPreference.channel == "feishu",
                        )
                    )
                    if exists_pref is None:
                        session.add(
                            NotificationPreference(
                                tenant_id=target_user.tenant_id,
                                user_id=target_user.id,
                                event_type="trade_fill",
                                channel="feishu",
                                enabled=True,
                                target_config_json={"webhook_url": settings.feishu_webhook_url},
                                cooldown_seconds=60,
                            )
                        )

            await session.commit()
            print("Seeded initial AlphaLynx workspace accounts.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_all())
