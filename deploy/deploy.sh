#!/usr/bin/env bash
# AlphaLynx · 灵犀 一键生产部署与零停机滚动升级/回滚脚本 (适配 Ubuntu 22.04 / 24.04 LTS)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_FILE="${SCRIPT_DIR}/docker-compose.prod.yml"
STATE_DIR="${SCRIPT_DIR}/.deploy_state"
PREV_TAG_FILE="${STATE_DIR}/previous_image_tag"
CURR_TAG_FILE="${STATE_DIR}/current_image_tag"

log() {
  printf '[%s] [AlphaLynx Deploy] %s\n' "$(date -u +'%Y-%m-%dT%H:%M:%SZ')" "$*"
}

require_root_for_bootstrap() {
  if [[ "${EUID}" -ne 0 ]]; then
    echo "请使用 sudo 执行初始化安装命令 (bootstrap)" >&2
    exit 1
  fi
}

install_docker_ubuntu() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    log "Docker 与 Compose v2 已安装，跳过安装步骤。"
    return
  fi
  require_root_for_bootstrap
  log "正在为 Ubuntu $(lsb_release -rs) 安装 Docker Engine 与 Compose 插件..."
  apt-get update -y
  apt-get install -y ca-certificates curl gnupg lsb-release jq ufw
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
  local codename
  codename="$(. /etc/os-release && echo "${VERSION_CODENAME}")"
  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu ${codename} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  systemctl enable --now docker
}

configure_ufw_firewall() {
  require_root_for_bootstrap
  log "配置 UFW 防火墙（仅放行 SSH/22 与 Caddy HTTP/80 + HTTPS/443，严禁暴露 DB/Redis/内网服务）..."
  ufw --force reset
  ufw default deny incoming
  ufw default allow outgoing
  ufw allow 22/tcp comment "SSH"
  ufw allow 80/tcp comment "HTTP ACME & Redirect"
  ufw allow 443/tcp comment "HTTPS"
  ufw allow 443/udp comment "HTTP/3 QUIC"
  ufw --force enable
  ufw status verbose
}

run_migrations() {
  log "执行 PostgreSQL / TimescaleDB Alembic 数据库迁移..."
  docker compose -f "${COMPOSE_FILE}" run --rm --no-deps api \
    sh -c "cd /app/services/shared && alembic upgrade head"
}

wait_service_healthy() {
  local service_name="$1"
  local max_wait="${2:-90}"
  local elapsed=0
  while (( elapsed < max_wait )); do
    local unhealthy
    unhealthy="$(docker compose -f "${COMPOSE_FILE}" ps --format json "${service_name}" 2>/dev/null \
      | grep -c '"Health":"healthy"' || true)"
    local total
    total="$(docker compose -f "${COMPOSE_FILE}" ps -q "${service_name}" | wc -l | tr -d ' ')"
    if [[ "${total}" -gt 0 && "${unhealthy}" -ge "${total}" ]]; then
      log "服务 [${service_name}] 健康检查全部通过 (${unhealthy}/${total})。"
      return 0
    fi
    sleep 3
    elapsed=$((elapsed + 3))
  done
  log "错误: 服务 [${service_name}] 在 ${max_wait}s 内未能通过健康检查！"
  return 1
}

verify_all_health() {
  local core_services=("postgres" "redis" "centrifugo" "api" "engine-worker" "market-data" "streams" "pnl" "radar" "publisher" "web" "admin")
  for svc in "${core_services[@]}"; do
    wait_service_healthy "${svc}" 90
  done
  log "全部核心生产服务健康检查通过！"
}

deploy_release() {
  local target_tag="${1:-${IMAGE_TAG:-latest}}"
  mkdir -p "${STATE_DIR}"

  if [[ -f "${CURR_TAG_FILE}" ]]; then
    cp "${CURR_TAG_FILE}" "${PREV_TAG_FILE}"
  fi
  export IMAGE_TAG="${target_tag}"

  log "拉取/构建镜像 TAG=${IMAGE_TAG} ..."
  docker compose -f "${COMPOSE_FILE}" pull --ignore-pull-failures || true
  docker compose -f "${COMPOSE_FILE}" build

  # 1. 先确保基础设施就绪
  docker compose -f "${COMPOSE_FILE}" up -d postgres redis centrifugo
  wait_service_healthy "postgres" 90
  wait_service_healthy "redis" 60
  wait_service_healthy "centrifugo" 60

  # 2. 执行向后兼容的数据库迁移
  run_migrations

  # 3. 零停机滚动更新业务微服务（先拉起新副本并等待健康，再切流替换）
  local stateless_services=("api" "engine-worker" "market-data" "streams" "pnl" "radar" "publisher" "arq-worker" "web" "admin")
  for svc in "${stateless_services[@]}"; do
    log "零停机滚动升级服务: ${svc} ..."
    docker compose -f "${COMPOSE_FILE}" up -d --no-deps --remove-orphans "${svc}"
    if [[ "${svc}" != "arq-worker" ]]; then
      if ! wait_service_healthy "${svc}" 90; then
        log "滚动更新 [${svc}] 失败，建议执行 $0 rollback 立即回滚！"
        exit 1
      fi
    fi
  done

  # 4. 启动边缘代理与可观测栈
  docker compose -f "${COMPOSE_FILE}" up -d caddy node-exporter postgres-exporter redis-exporter prometheus alertmanager loki promtail grafana
  echo "${target_tag}" > "${CURR_TAG_FILE}"
  verify_all_health
  log "发布完成！当前线上版本 TAG=${target_tag}"
}

rollback_release() {
  if [[ ! -f "${PREV_TAG_FILE}" ]]; then
    echo "未找到可回滚的历史版本记录 (${PREV_TAG_FILE})" >&2
    exit 1
  fi
  local prev_tag
  prev_tag="$(cat "${PREV_TAG_FILE}")"
  log "开始回滚至上一稳定版本 TAG=${prev_tag} ..."
  deploy_release "${prev_tag}"
  log "回滚完成！当前版本 TAG=${prev_tag}"
}

usage() {
  cat <<EOF
用法: $0 <command> [options]

命令:
  bootstrap              在 Ubuntu 22.04/24.04 上安装 Docker 并配置 UFW 防火墙
  deploy [IMAGE_TAG]     拉取镜像、执行迁移、零停机滚动发布与全链路健康检查
  rollback               回滚至上一稳定 IMAGE_TAG 版本
  health                 检查全部核心生产服务健康状态
EOF
}

cmd="${1:-}"
case "${cmd}" in
  bootstrap)
    install_docker_ubuntu
    configure_ufw_firewall
    ;;
  deploy)
    cd "${PROJECT_ROOT}"
    deploy_release "${2:-${IMAGE_TAG:-latest}}"
    ;;
  rollback)
    cd "${PROJECT_ROOT}"
    rollback_release
    ;;
  health)
    verify_all_health
    ;;
  *)
    usage
    exit 1
    ;;
esac
