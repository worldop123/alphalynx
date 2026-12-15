"""补充 bots 表缺失的 universe_config_json 与 radar_risk_acknowledged_at 字段。

Revision ID: 0014_bot_universe_cols
Revises: 0013_datahub_2_and_metrics
Create Date: 2026-12-14 06:50:00+00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0014_bot_universe_cols"
down_revision: str | None = "0013_datahub_2_and_metrics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE bots ADD COLUMN IF NOT EXISTS universe_config_json JSONB;")
    op.execute(
        "ALTER TABLE bots ADD COLUMN IF NOT EXISTS radar_risk_acknowledged_at TIMESTAMPTZ;"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS radar_risk_acknowledged_at;")
    op.execute("ALTER TABLE bots DROP COLUMN IF EXISTS universe_config_json;")
