#!/usr/bin/env bash
# PostgreSQL 每日全量备份 + WAL 增量日志同步至 AWS S3（30 天保留策略）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_FILE="${SCRIPT_DIR}/../docker-compose.prod.yml"
BACKUP_BUCKET="${ALPHALYNX_BACKUP_S3_BUCKET:?请设置 ALPHALYNX_BACKUP_S3_BUCKET}"
S3_PREFIX="${ALPHALYNX_BACKUP_S3_PREFIX:-alphalynx-pg-backups}"
AWS_REGION="${AWS_REGION:-ap-northeast-1}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-30}"
WORK_DIR="${BACKUP_WORK_DIR:-/var/backups/alphalynx}"
STAMP="$(date -u +'%Y%m%dT%H%M%SZ')"

mkdir -p "${WORK_DIR}/base" "${WORK_DIR}/wal"

ensure_s3_lifecycle() {
  aws s3api put-bucket-lifecycle-configuration \
    --region "${AWS_REGION}" \
    --bucket "${BACKUP_BUCKET}" \
    --lifecycle-configuration "{
      \"Rules\": [{
        \"ID\": \"AlphaLynx-PG-30Day-Retention\",
        \"Filter\": {\"Prefix\": \"${S3_PREFIX}/\"},
        \"Status\": \"Enabled\",
        \"Expiration\": {\"Days\": ${RETENTION_DAYS}}
      }]
    }"
}

run_full_backup() {
  local dump_file="${WORK_DIR}/base/alphalynx_full_${STAMP}.dump"
  local sha_file="${dump_file}.sha256"

  echo "[$(date -u +'%FT%TZ')] 开始执行 PostgreSQL 全量逻辑+物理基准备份..."
  docker compose -f "${COMPOSE_FILE}" exec -T postgres \
    sh -c 'PGPASSWORD="$(cat /run/secrets/postgres_admin_password)" pg_dump -U alphalynx_admin -d alphalynx -Fc -Z 6' \
    > "${dump_file}"

  sha256sum "${dump_file}" > "${sha_file}"

  aws s3 cp "${dump_file}" "s3://${BACKUP_BUCKET}/${S3_PREFIX}/base/$(basename "${dump_file}")" \
    --region "${AWS_REGION}" --sse aws:kms
  aws s3 cp "${sha_file}" "s3://${BACKUP_BUCKET}/${S3_PREFIX}/base/$(basename "${sha_file}")" \
    --region "${AWS_REGION}" --sse aws:kms

  find "${WORK_DIR}/base" -type f -mtime +3 -delete
  echo "[$(date -u +'%FT%TZ')] 全量备份上传 S3 完成: s3://${BACKUP_BUCKET}/${S3_PREFIX}/base/$(basename "${dump_file}")"
}

sync_wal_archive() {
  echo "[$(date -u +'%FT%TZ')] 同步增量 WAL 归档段至 S3..."
  local wal_container_dir="/var/lib/postgresql/wal_archive"
  local local_wal="${WORK_DIR}/wal"
  local pg_cid
  pg_cid="$(docker compose -f "${COMPOSE_FILE}" ps -q postgres)"
  docker cp "${pg_cid}:${wal_container_dir}/." "${local_wal}/" || true
  aws s3 sync "${local_wal}/" "s3://${BACKUP_BUCKET}/${S3_PREFIX}/wal/" \
    --region "${AWS_REGION}" --sse aws:kms
  find "${local_wal}" -type f -mmin +1440 -delete
}

sync_parquet_archive() {
  local parquet_dir="${DATAHUB_PARQUET_DIR:-/var/lib/alphalynx/parquet}"
  if [[ -d "${parquet_dir}" ]]; then
    echo "[$(date -u +'%FT%TZ')] 同步 DataHub 2.0 Parquet 冷归档分片至 S3..."
    aws s3 sync "${parquet_dir}/" "s3://${BACKUP_BUCKET}/${S3_PREFIX}/parquet/" \
      --region "${AWS_REGION}" --sse aws:kms
  else
    echo "[$(date -u +'%FT%TZ')] 跳过 Parquet 冷归档（目录不存在: ${parquet_dir}）"
  fi
}

case "${1:-all}" in
  lifecycle)
    ensure_s3_lifecycle
    ;;
  full)
    run_full_backup
    sync_wal_archive
    sync_parquet_archive
    ;;
  wal)
    sync_wal_archive
    ;;
  parquet)
    sync_parquet_archive
    ;;
  all)
    ensure_s3_lifecycle
    run_full_backup
    sync_wal_archive
    sync_parquet_archive
    ;;
  *)
    echo "用法: $0 {all|full|wal|parquet|lifecycle}" >&2
    exit 1
    ;;
esac
