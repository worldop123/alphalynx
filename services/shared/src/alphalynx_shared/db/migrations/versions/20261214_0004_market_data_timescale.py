"""新增公共行情主数据、TimescaleDB ohlcv / funding_rates 超表与下载断点表。

Revision ID: 0004_market_data_timescale
Revises: 0003_exchange_accounts
Create Date: 2026-12-14 00:40:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alphalynx_shared.db.base import DecimalNumeric

revision: str = "0004_market_data_timescale"
down_revision: str | Sequence[str] | None = "0003_exchange_accounts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """创建 assets/markets/ohlcv/funding_rates/market_download_checkpoints 与 TimescaleDB 策略。"""
    op.create_table(
        "assets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("canonical_symbol", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), server_default="", nullable=False),
        sa.Column("coingecko_id", sa.String(length=120), nullable=True),
        sa.Column("market_cap_usd", DecimalNumeric(), nullable=True),
        sa.Column("market_cap_rank", sa.Integer(), nullable=True),
        sa.Column("sectors_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("symbol_aliases_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("multiplier_map_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("canonical_symbol", name="uq_assets_canonical_symbol"),
    )
    op.create_index("ix_assets_coingecko_id", "assets", ["coingecko_id"], unique=False)

    op.create_table(
        "markets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("asset_id", sa.Uuid(), nullable=True),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("exchange_symbol", sa.String(length=80), nullable=False),
        sa.Column("base", sa.String(length=32), nullable=False),
        sa.Column("canonical_base", sa.String(length=32), nullable=False),
        sa.Column("base_multiplier", DecimalNumeric(), server_default="1", nullable=False),
        sa.Column("quote", sa.String(length=32), nullable=False),
        sa.Column("settle", sa.String(length=32), nullable=True),
        sa.Column("market_type", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="active", nullable=False),
        sa.Column("active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("tick_size", DecimalNumeric(), nullable=False),
        sa.Column("step_size", DecimalNumeric(), nullable=False),
        sa.Column("min_amount", DecimalNumeric(), nullable=False),
        sa.Column("min_notional", DecimalNumeric(), server_default="0", nullable=False),
        sa.Column("contract_size", DecimalNumeric(), server_default="1", nullable=False),
        sa.Column("max_leverage", DecimalNumeric(), nullable=True),
        sa.Column("leverage_tiers_json", sa.JSON(), server_default="[]", nullable=False),
        sa.Column("expiry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("extra_json", sa.JSON(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["asset_id"], ["assets.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("exchange", "symbol", name="uq_markets_exchange_symbol"),
    )
    op.create_index("ix_markets_asset_id", "markets", ["asset_id"], unique=False)
    op.create_index("ix_markets_canonical_symbol", "markets", ["canonical_base"], unique=False)
    op.create_index("ix_markets_exchange_status", "markets", ["exchange", "status"], unique=False)

    op.create_table(
        "ohlcv",
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("open_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("open", DecimalNumeric(), nullable=False),
        sa.Column("high", DecimalNumeric(), nullable=False),
        sa.Column("low", DecimalNumeric(), nullable=False),
        sa.Column("close", DecimalNumeric(), nullable=False),
        sa.Column("volume", DecimalNumeric(), nullable=False),
        sa.Column("quote_volume", DecimalNumeric(), nullable=True),
        sa.Column("trades_count", sa.Integer(), nullable=True),
        sa.Column("is_closed", sa.Boolean(), server_default="true", nullable=False),
        sa.PrimaryKeyConstraint("exchange", "symbol", "timeframe", "open_time"),
    )
    op.create_index(
        "ix_ohlcv_lookup",
        "ohlcv",
        ["exchange", "symbol", "timeframe", "open_time"],
        unique=False,
    )

    op.create_table(
        "funding_rates",
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("funding_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("funding_rate", DecimalNumeric(), nullable=False),
        sa.Column("mark_price", DecimalNumeric(), nullable=True),
        sa.Column("index_price", DecimalNumeric(), nullable=True),
        sa.PrimaryKeyConstraint("exchange", "symbol", "funding_time"),
    )
    op.create_index(
        "ix_funding_rates_lookup",
        "funding_rates",
        ["exchange", "symbol", "funding_time"],
        unique=False,
    )

    op.create_table(
        "market_download_checkpoints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("data_type", sa.String(length=24), nullable=False),
        sa.Column("timeframe", sa.String(length=16), server_default="", nullable=False),
        sa.Column("last_synced_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("earliest_ms", sa.BigInteger(), nullable=True),
        sa.Column("records_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.String(length=24), server_default="in_progress", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "exchange",
            "symbol",
            "data_type",
            "timeframe",
            name="uq_download_checkpoint_key",
        ),
    )

    # PostgreSQL + TimescaleDB 超表、分块压缩与保留策略
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'timescaledb') THEN
                PERFORM create_hypertable(
                    'ohlcv', 'open_time',
                    chunk_time_interval => INTERVAL '7 days',
                    if_not_exists => TRUE
                );
                ALTER TABLE ohlcv SET (
                    timescaledb.compress,
                    timescaledb.compress_segmentby = 'exchange,symbol,timeframe',
                    timescaledb.compress_orderby = 'open_time DESC'
                );
                PERFORM add_compression_policy('ohlcv', INTERVAL '7 days', if_not_exists => TRUE);
                PERFORM add_retention_policy('ohlcv', INTERVAL '365 days', if_not_exists => TRUE);

                PERFORM create_hypertable(
                    'funding_rates', 'funding_time',
                    chunk_time_interval => INTERVAL '30 days',
                    if_not_exists => TRUE
                );
                ALTER TABLE funding_rates SET (
                    timescaledb.compress,
                    timescaledb.compress_segmentby = 'exchange,symbol',
                    timescaledb.compress_orderby = 'funding_time DESC'
                );
                PERFORM add_compression_policy(
                    'funding_rates', INTERVAL '30 days', if_not_exists => TRUE
                );
                PERFORM add_retention_policy(
                    'funding_rates', INTERVAL '730 days', if_not_exists => TRUE
                );
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    """回滚删除公共行情表与断点表。"""
    op.drop_table("market_download_checkpoints")
    op.drop_index("ix_funding_rates_lookup", table_name="funding_rates")
    op.drop_table("funding_rates")
    op.drop_index("ix_ohlcv_lookup", table_name="ohlcv")
    op.drop_table("ohlcv")
    op.drop_index("ix_markets_exchange_status", table_name="markets")
    op.drop_index("ix_markets_canonical_symbol", table_name="markets")
    op.drop_index("ix_markets_asset_id", table_name="markets")
    op.drop_table("markets")
    op.drop_index("ix_assets_coingecko_id", table_name="assets")
    op.drop_table("assets")
