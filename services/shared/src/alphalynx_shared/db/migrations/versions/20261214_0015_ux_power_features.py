"""新增用户级夜间免打扰字段、bots 收藏/分组/来源/汇总通知字段及向导草稿表 bot_drafts。

Revision ID: 0015_ux_power_features
Revises: 0014_bot_universe_cols
Create Date: 2026-12-14 07:45:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_ux_power_features"
down_revision: str | None = "0014_bot_universe_cols"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE bots ADD COLUMN IF NOT EXISTS tags_json JSONB NOT NULL DEFAULT '[]'::jsonb;"
    )
    op.execute(
        "ALTER TABLE bots ADD COLUMN IF NOT EXISTS is_pinned BOOLEAN NOT NULL DEFAULT false;"
    )
    op.execute("ALTER TABLE bots ADD COLUMN IF NOT EXISTS source_bot_id UUID;")
    op.execute(
        "ALTER TABLE bots ADD COLUMN IF NOT EXISTS notification_mode VARCHAR(24) NOT NULL DEFAULT 'smart_summary';"
    )
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS quiet_hours_enabled BOOLEAN NOT NULL DEFAULT false;"
    )
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS quiet_hours_start VARCHAR(8) NOT NULL DEFAULT '23:00';"
    )
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS quiet_hours_end VARCHAR(8) NOT NULL DEFAULT '08:00';"
    )
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS quiet_hours_tz VARCHAR(64) NOT NULL DEFAULT 'Asia/Shanghai';"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS bot_drafts (
            id UUID PRIMARY KEY,
            tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            draft_key VARCHAR(64) NOT NULL DEFAULT 'create_wizard',
            payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_bot_draft_user_key UNIQUE (user_id, draft_key)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS bot_drafts;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS quiet_hours_tz;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS quiet_hours_end;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS quiet_hours_start;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS quiet_hours_enabled;")
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS notification_mode;")
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS source_bot_id;")
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS is_pinned;")
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS tags_json;")
