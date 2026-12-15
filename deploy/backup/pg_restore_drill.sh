#!/usr/bin/env bash
# AlphaLynx PostgreSQL S3 备份自动恢复演练脚本（建议每周定时自动演练并输出 RTO/校验报告）
set -euo pipefail

BACKUP_BUCKET="${ALPHALYNX_BACKUP_S3_BUCKET:?请设置 ALPHALYNX_BACKUP_S3_BUCKET}"
S3_PREFIX="${ALPHALYNX_BACKUP_S3_PREFIX:-alphalynx-pg-backups}"
AWS_REGION="${AWS_REGION:-ap-northeast-1}"
DRILL_DIR="$(mktemp -d /tmp/alphalynx_restore_drill.XXXXXX)"
DRILL_CONTAINER="alphalynx-restore-drill-$$"
DRILL_PASS="drill_$(openssl rand -hex 12)"

cleanup() {
  docker rm -f "${DRILL_CONTAINER}" >/dev/null 2>&1 || true
  rm -rf "${DRILL_DIR}"
}
trap cleanup EXIT

started_ts="$(date +%s)"
echo "[$(date -u +'%FT%TZ')] 1. 查询 S3 最新全量备份..."
latest_key="$(aws s3 ls "s3://${BACKUP_BUCKET}/${S3_PREFIX}/base/" --region "${AWS_REGION}" \
  | grep '\.dump$' | sort | tail -n 1 | awk '{print $4}')"
if [[ -z "${latest_key}" ]]; then
  echo "错误: S3 中未找到可用的 .dump 备份文件" >&2
  exit 1
fi

local_dump="${DRILL_DIR}/${latest_key}"
local_sha="${local_dump}.sha256"
aws s3 cp "s3://${BACKUP_BUCKET}/${S3_PREFIX}/base/${latest_key}" "${local_dump}" --region "${AWS_REGION}"
aws s3 cp "s3://${BACKUP_BUCKET}/${S3_PREFIX}/base/${latest_key}.sha256" "${local_sha}" --region "${AWS_REGION}"

echo "[$(date -u +'%FT%TZ')] 2. 校验 SHA-256 完整性..."
expected_hash="$(awk '{print $1}' "${local_sha}")"
actual_hash="$(sha256sum "${local_dump}" | awk '{print $1}')"
if [[ "${expected_hash}" != "${actual_hash}" ]]; then
  echo "错误: 备份文件校验和不匹配! expected=${expected_hash} actual=${actual_hash}" >&2
  exit 1
fi

echo "[$(date -u +'%FT%TZ')] 3. 启动隔离 TimescaleDB 演练容器 (${DRILL_CONTAINER})..."
docker run -d --name "${DRILL_CONTAINER}" \
  -e POSTGRES_DB=alphalynx \
  -e POSTGRES_USER=alphalynx_admin \
  -e "POSTGRES_PASSWORD=${DRILL_PASS}" \
  timescale/timescaledb:latest-pg16 >/dev/null

until docker exec "${DRILL_CONTAINER}" pg_isready -U alphalynx_admin -d alphalynx >/dev/null 2>&1; do
  sleep 2
done

echo "[$(date -u +'%FT%TZ')] 4. 恢复全量备份并验证核心表数据完整性..."
cat "${local_dump}" | docker exec -i -e "PGPASSWORD=${DRILL_PASS}" "${DRILL_CONTAINER}" \
  pg_restore -U alphalynx_admin -d alphalynx --clean --if-exists --no-owner

docker exec -e "PGPASSWORD=${DRILL_PASS}" "${DRILL_CONTAINER}" \
  psql -U alphalynx_admin -d alphalynx -c "
    SELECT
      (SELECT COUNT(*) FROM users) AS users_cnt,
      (SELECT COUNT(*) FROM bots) AS bots_cnt,
      (SELECT COUNT(*) FROM exchange_accounts) AS accounts_cnt;
  "

ended_ts="$(date +%s)"
echo "[$(date -u +'%FT%TZ')] 恢复演练成功！耗时 RTO=$((ended_ts - started_ts)) 秒，备份=${latest_key}"
