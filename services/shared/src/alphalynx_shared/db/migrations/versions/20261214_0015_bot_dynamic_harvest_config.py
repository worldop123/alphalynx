"""新增 bots.dynamic_position_config_json 字段支持智能仓位与净利收割引擎。

Revision ID: 0015_bot_dynamic_harvest_config
Revises: 0014_bot_universe_cols
Create Date: 2026-12-14 08:50:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015_bot_dynamic_harvest_config"
down_revision: str | None = "0014_bot_universe_cols"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE bots ADD COLUMN IF NOT EXISTS dynamic_position_config_json JSONB;"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS dynamic_position_config_json;")
