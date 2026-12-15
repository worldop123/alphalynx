#!/bin/sh
set -eu
# 生产环境从 Docker Secret 动态同步 alphalynx_app 密码，避免保留默认占位密码
if [ -n "${APP_DB_PASSWORD_FILE:-}" ] && [ -f "${APP_DB_PASSWORD_FILE}" ]; then
    APP_PW="$(tr -d '\r\n' < "${APP_DB_PASSWORD_FILE}")"
    psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER}" --dbname "${POSTGRES_DB}" \
        -v app_pw="${APP_PW}" \
        -c "ALTER ROLE alphalynx_app WITH PASSWORD :'app_pw';"
fi
