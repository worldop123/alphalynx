-- ==============================================================================
-- AlphaLynx · 灵犀 PostgreSQL 16 + TimescaleDB 初始化脚本
-- 创建非超级用户应用角色 alphalynx_app，确保 Row-Level Security (RLS) 强制生效
-- ==============================================================================

CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'alphalynx_app') THEN
        CREATE ROLE alphalynx_app WITH LOGIN PASSWORD 'change_me_app_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE alphalynx TO alphalynx_app;
GRANT USAGE ON SCHEMA public TO alphalynx_app;

-- 后续由 Alembic 创建的表需要默认授予 alphalynx_app 读写权限（不可拥有 BYPASSRLS）
ALTER DEFAULT PRIVILEGES FOR ROLE alphalynx_admin IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO alphalynx_app;
ALTER DEFAULT PRIVILEGES FOR ROLE alphalynx_admin IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO alphalynx_app;
