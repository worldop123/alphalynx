"""新增 DataHub 2.0 表结构、防幸存者偏差数据集版本与 TimescaleDB 压缩/保留策略。

Revision ID: 0013_datahub_2_and_metrics
Revises: 0012_vaults_earn_schemes
Create Date: 2026-12-14 06:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_datahub_2_and_metrics"
down_revision: str | None = "0012_vaults_earn_schemes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "symbol_lineage_mappings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("legacy_symbol", sa.String(length=64), nullable=False),
        sa.Column("canonical_symbol", sa.String(length=64), nullable=False),
        sa.Column("lineage_type", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("conversion_ratio", sa.Numeric(36, 18), nullable=False),
        sa.Column("listed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delisted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("exchange", "legacy_symbol", name="uq_lineage_ex_legacy"),
    )
    op.create_index(
        "ix_lineage_canonical_status",
        "symbol_lineage_mappings",
        ["canonical_symbol", "status"],
    )

    op.create_table(
        "datahub_datasets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("dataset_version", sa.String(length=64), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("includes_delisted", sa.Boolean(), nullable=False),
        sa.Column("symbols_count", sa.Integer(), nullable=False),
        sa.Column("bars_count", sa.Integer(), nullable=False),
        sa.Column("black_swan_packs_json", sa.JSON(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dataset_version"),
    )

    op.create_table(
        "data_collector_health",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("collector_name", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("requires_key", sa.Boolean(), nullable=False),
        sa.Column("has_key", sa.Boolean(), nullable=False),
        sa.Column("circuit_open", sa.Boolean(), nullable=False),
        sa.Column("records_ingested", sa.Integer(), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("collector_name"),
    )

    op.create_table(
        "data_quality_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("exchange", sa.String(length=32), nullable=False),
        sa.Column("symbol", sa.String(length=64), nullable=False),
        sa.Column("timeframe", sa.String(length=16), nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("records_affected", sa.Integer(), nullable=False),
        sa.Column("details_json", sa.JSON(), nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dq_events_sym_time",
        "data_quality_events",
        ["exchange", "symbol", "detected_at"],
    )

    op.create_table(
        "external_metric_points",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("source", sa.String(length=48), nullable=False),
        sa.Column("metric_key", sa.String(length=80), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("value", sa.Numeric(36, 18), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ext_metrics_lookup",
        "external_metric_points",
        ["source", "metric_key", "observed_at"],
    )

    op.create_table(
        "synthetic_panoramic_indices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("equal_weight_index", sa.Numeric(36, 18), nullable=False),
        sa.Column("altcoin_season_index", sa.Numeric(36, 18), nullable=False),
        sa.Column("global_weighted_funding_heat", sa.Numeric(36, 18), nullable=False),
        sa.Column("opt_25d_skew", sa.Numeric(36, 18), nullable=False),
        sa.Column("opt_term_structure_iv_diff", sa.Numeric(36, 18), nullable=False),
        sa.Column("opt_vrp", sa.Numeric(36, 18), nullable=False),
        sa.Column("components_json", sa.JSON(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_syn_panoramic_time", "synthetic_panoramic_indices", ["computed_at"])

    op.create_table(
        "macro_event_impact_stats",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_code", sa.String(length=32), nullable=False),
        sa.Column("asset_symbol", sa.String(length=16), nullable=False),
        sa.Column("window_label", sa.String(length=8), nullable=False),
        sa.Column("sample_count", sa.Integer(), nullable=False),
        sa.Column("avg_abs_move_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("max_move_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("up_probability_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "event_code", "asset_symbol", "window_label", name="uq_macro_impact_key"
        ),
    )

    op.create_table(
        "black_swan_scenarios",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(length=48), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("event_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("btc_shock_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("eth_shock_pct", sa.Numeric(36, 18), nullable=False),
        sa.Column("funding_rate_shock", sa.Numeric(36, 18), nullable=False),
        sa.Column("delisted_symbols_json", sa.JSON(), nullable=False),
        sa.Column("bars_sample_json", sa.JSON(), nullable=False),
        sa.Column("summary_zh", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )

    with op.batch_alter_table("backtest_jobs") as batch_op:
        batch_op.add_column(sa.Column("dataset_version", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column(
                "include_delisted", sa.Boolean(), server_default=sa.true(), nullable=False
            )
        )

    with op.batch_alter_table("backtests") as batch_op:
        batch_op.add_column(
            sa.Column(
                "dataset_version",
                sa.String(length=64),
                server_default="ds_v2_survivor_free_default",
                nullable=False,
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("backtests") as batch_op:
        batch_op.drop_column("dataset_version")

    with op.batch_alter_table("backtest_jobs") as batch_op:
        batch_op.drop_column("include_delisted")
        batch_op.drop_column("dataset_version")

    op.drop_table("black_swan_scenarios")
    op.drop_table("macro_event_impact_stats")
    op.drop_table("synthetic_panoramic_indices")
    op.drop_table("external_metric_points")
    op.drop_table("data_quality_events")
    op.drop_table("data_collector_health")
    op.drop_table("datahub_datasets")
    op.drop_table("symbol_lineage_mappings")
