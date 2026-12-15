"""Alembic 异步迁移环境脚本。"""

import asyncio
from logging.config import fileConfig

from alembic import context
from alphalynx_shared.config import get_settings
from alphalynx_shared.db import models  # noqa: F401 确保全部 ORM 模型注册至 metadata
from alphalynx_shared.db.base import Base
from sqlalchemy import pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_migration_url() -> str:
    """迁移优先使用管理员连接串（具备建表与启用 RLS 权限）。"""
    settings = get_settings()
    return settings.database_admin_url


def run_migrations_offline() -> None:
    """离线模式生成 SQL 迁移脚本。"""
    context.configure(
        url=_get_migration_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """在已建立的同步连接上下文中执行迁移。"""
    if connection.dialect.name == "postgresql":
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS alembic_version "
                "(version_num VARCHAR(128) NOT NULL, "
                "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
            )
        )
        connection.execute(
            text("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")
        )
        connection.commit()
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """在线异步执行数据库迁移。"""
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _get_migration_url()
    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """在线迁移入口。"""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
