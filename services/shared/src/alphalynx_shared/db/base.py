"""SQLAlchemy 2.0 异步数据库基础类、Decimal 字段映射与 RLS 事务上下文注入。"""

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, MetaData, Numeric, String, text
from sqlalchemy.ext.asyncio import (
    AsyncAttrs,
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from alphalynx_shared.types import to_decimal, utc_now

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class DecimalNumeric(TypeDecorator[Decimal]):
    """强制使用 Decimal 读写 Numeric(36, 18)，杜绝 float 精度丢失。

    PostgreSQL 原生使用 NUMERIC(36, 18)；SQLite 测试环境使用定长字符串存储以避免
    SQLite NUMERIC 亲和类型隐式转为 IEEE-754 float。
    """

    impl = Numeric(36, 18, asdecimal=True)
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Numeric(36, 18, asdecimal=True))
        return dialect.type_descriptor(String(64))

    def process_bind_param(
        self, value: Decimal | int | str | None, dialect: Any
    ) -> Decimal | str | None:
        if value is None:
            return None
        dec = to_decimal(value)
        if dialect.name == "postgresql":
            return dec
        return format(dec, "f")

    def process_result_value(self, value: Any, dialect: Any) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        return Decimal(str(value))


class Base(AsyncAttrs, DeclarativeBase):
    """全局 ORM 声明基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """UTC 创建与更新时间混入类。"""

    created_at: Mapped[Any] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        nullable=False,
    )
    updated_at: Mapped[Any] = mapped_column(
        DateTime(timezone=True),
        default=utc_now,
        onupdate=utc_now,
        nullable=False,
    )


class TenantMixin:
    """多租户隔离字段混入类（配合 PostgreSQL RLS 使用）。"""

    tenant_id: Mapped[uuid.UUID] = mapped_column(index=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(index=True, nullable=False)


def create_async_db_engine(
    database_url: str,
    *,
    pool_size: int = 20,
    max_overflow: int = 10,
    echo: bool = False,
) -> AsyncEngine:
    """创建异步 SQLAlchemy 引擎（兼容 PostgreSQL 与测试期 SQLite）。"""
    if database_url.startswith("sqlite"):
        return create_async_engine(database_url, echo=echo)
    return create_async_engine(
        database_url,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        echo=echo,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """创建异步 Session 工厂。"""
    return async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )


async def set_rls_context(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str | None = None,
) -> None:
    """在当前数据库事务内注入 PostgreSQL RLS 租户、用户与角色上下文。"""
    bind = session.get_bind()
    dialect_name = bind.dialect.name if bind is not None else ""
    if dialect_name != "postgresql":
        return

    # 使用 SET LOCAL 确保上下文严格限定于当前事务生命周期，防止连接池串租户
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )
    await session.execute(
        text("SELECT set_config('app.current_user_id', :user_id, true)"),
        {"user_id": str(user_id)},
    )
    await session.execute(
        text("SELECT set_config('app.current_role', :role, true)"),
        {"role": role or "user"},
    )
