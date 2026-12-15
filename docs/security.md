# AlphaLynx · 灵犀 安全架构与审计报告 (`docs/security.md`)

> 品牌：AlphaLynx · 灵犀 — 洞见先机，纪律执行 / See the Alpha. Trade with Discipline.  
> 文档范围：凭证与密钥管理、日志/异常/Sentry 脱敏、API 鉴权与越权防护、前端安全、基础设施与容器加固、CI 供应链与 SAST 门禁。

---

## 1. 交易所凭证与零明文泄密体系

### 1.1 非托管与权限强制约束

- 平台不托管任何用户资金；仅允许绑定具备 `read + trade` 权限的交易所 API Key。
- 绑定接口（`POST /api/v1/credentials`、`POST /api/v1/exchange-accounts`）在入库前调用交易所适配器权限检测（`check_api_permissions()` / `inspect_api_permissions()`），一旦检测到提现权限（`withdraw=True`）立即拒绝并返回 `WithdrawPermissionForbiddenError`。
- 绑定后响应仅返回 `masked_api_key`（仅保留前 4 后 4 位，如 `USER****8888`）与平台出口 IP 列表，引导用户在交易所配置 IP 白名单。

### 1.2 AES-256-GCM 双层信封加密与服务隔离

- **加密结构**：每条 `exchange_accounts` / `exchange_credentials` / `users.totp_secret_encrypted` 记录生成独立的 256-bit 随机 **DEK**（数据加密密钥），配合 12 字节随机 GCM Nonce 对字段进行 AES-256-GCM 加密；DEK 本身由 **KEK**（主密钥）+ 绑定 `tenant_id:user_id:credential_id` 的 **AAD**（关联认证数据）加密保存，防止跨租户/跨用户密文移植。
- **职责隔离**：`services/api` 只负责信封加密落库与返回前 4 后 4 位脱敏视图；仅 `services/engine` 解密（[credentials.py](file:///d:/oooo/oodr/services/engine/src/alphalynx_engine/exchanges/credentials.py)）。
- **防重查重**：使用 `HMAC-SHA256(pepper, exchange:env:api_key)` 生成不可逆指纹 `key_fingerprint`。

### 1.3 日志、异常、Sentry 与 API 响应脱敏

- **结构化日志与标准库兜底过滤器**：[logging.py](file:///d:/oooo/oodr/services/shared/src/alphalynx_shared/logging.py) 提供 `_redact_event_dict`（Structlog 处理器）与 `SensitiveDataLogFilter`（标准库 `logging.Filter`），自动识别并替换为 `***REDACTED***`：
  - 敏感键名：`api_key`、`api_secret`、`secret_key`、`client_secret`、`webhook_secret`、`passphrase`、`password`、`private_key`、`master_key`、`dek`、`kek`、`vault_token`、`authorization`、`jwt`、`token`、`signature`、`hmac`、`ok-access-*`、`x-mbx-apikey`、`x-api-key`、`cookie`、`totp_secret`、`recovery_code`、`bot_token`、`resend_api_key`。
  - 文本内联模式：`k=v`、`JSON` 键值、URL 查询串、`Bearer <token>`。
- **内存凭证安全表示**：`ExchangeSecretPayload`（[envelope.py](file:///d:/oooo/oodr/services/shared/src/alphalynx_shared/crypto/envelope.py)）重写 `__repr__` 与 `__str__`，防止堆栈或调试输出打印明文；API 请求模型均使用 Pydantic `SecretStr`。
- **Sentry 事件脱敏钩子**：`scrub_sentry_event` 清理 `request.headers`、`request.data`、`request.query_string`、`cookies`、`extra`、`contexts`、`breadcrumbs`、`exception`。
- **错误响应清洗**：[main.py](file:///d:/oooo/oodr/services/api/src/alphalynx_api/main.py) 中 `AlphaLynxError` 处理器使用 `redact_text` / `redact_value` 脱敏异常信息与明细；`RequestValidationError`（422）移除原始 `input` 字段并脱敏错误信息。

---

## 2. 主密钥 (KEK) 平滑轮换方案与运维手册

### 2.1 多版本密钥环设计

- [kms.py](file:///d:/oooo/oodr/services/shared/src/alphalynx_shared/crypto/kms.py) 提供 `MultiVersionMasterKeyProvider`（支持环境变量 `ALPHALYNX_KMS_KEYRING_JSON` 或 HashiCorp Vault 多版本字段）。
- 轮换期间密钥环同时持有旧版本（如 `v1`）与目标版本（如 `v2`），`current_key_id` 指向 `v2`，使新写入立即使用 `v2`，同时旧记录仍可无缝解密。

### 2.2 轮换执行脚本 (`scripts/rotate_master_key.py`)

[rotate_master_key.py](file:///d:/oooo/oodr/scripts/rotate_master_key.py) 调用 `EnvelopeCipher.rewrap_account_secrets_dek` / `rewrap_envelope_dek`（仅用旧 KEK + AAD 解封 DEK，再用新 KEK 与新随机 Nonce 重加密 DEK，不触碰明文且密文保持不变），覆盖 `exchange_accounts`、`exchange_credentials` 与 `users.totp_secret_encrypted`：

1. **生成新 256-bit 主密钥并写入 Vault / 密钥环**：
   ```bash
   python -c "import os, base64; print(base64.b64encode(os.urandom(32)).decode())"
   ```
2. **Dry-run 预检（仅校验旧 KEK 解封与统计数量，不写库）**：
   ```bash
   ALPHALYNX_KMS_KEYRING_JSON='{"v1":"<OLD_B64>","v2":"<NEW_B64>"}' \
   python scripts/rotate_master_key.py --target-key-id v2 --dry-run
   ```
3. **正式执行 DEK 重加密（幂等，已为 `v2` 的记录自动跳过）**：
   ```bash
   ALPHALYNX_KMS_KEYRING_JSON='{"v1":"<OLD_B64>","v2":"<NEW_B64>"}' \
   python scripts/rotate_master_key.py --target-key-id v2
   ```
4. **验证并下线旧 KEK**：确认各表 `key_id` 全部升级为 `v2` 且 `engine` 重启可用后，从密钥环移除 `v1` 并将 `ALPHALYNX_KMS_KEY_ID` 设为 `v2`。

---

## 3. API 认证、授权、越权与边界防护

### 3.1 JWT 与 Refresh Token 盗用检测

- **JWT 算法固定**：[auth.py](file:///d:/oooo/oodr/services/api/src/alphalynx_api/auth.py) 中 `verify_hs256_jwt` 显式解码 JWT Header，强制校验 `alg == "HS256"` 与 `typ in (None, "JWT")`，彻底拒绝 `alg: none` 与算法混淆伪造；校验 `nbf` 与 `exp` 及黑名单 `jti`。
- **生产密钥强度门禁**：[config.py](file:///d:/oooo/oodr/services/shared/src/alphalynx_shared/config.py) 的 `validate_production_secrets` 与 `validate_kms_in_production` 在 `env == "production"` 时强制拒绝 `local_file` KMS 与默认值/短密钥（`< 32` 字符或 `change_me_` 前缀）。
- **Refresh Token 轮换与家族吊销**：[routes/auth.py](file:///d:/oooo/oodr/services/api/src/alphalynx_api/routes/auth.py) 每次刷新吊销旧 `jti`；若检测到已使用/已吊销令牌重放，立即吊销同一 `family_id` 下全部刷新令牌，拉黑相关 `jti`，并写入 `AuditLog(action="auth.refresh_token_reuse_detected")`。

### 3.2 多租户与越权隔离（IDOR 防护）

- **应用层**：所有用户端接口通过 `get_current_user` + `get_rls_session` 获取认证上下文，并在查询中显式约束 `user_id == ctx.user_id`（本次审计已修复 `GET /api/v1/credentials` 仅按 `tenant_id` 过滤导致同租户跨用户可见的问题）。
- **数据库层兜底**：所有业务表均启用 PostgreSQL **RLS**（[rls.py](file:///d:/oooo/oodr/services/shared/src/alphalynx_shared/db/rls.py)），每次请求在事务内注入 `app.current_tenant_id`、`app.current_user_id`、`app.current_role`。
- **实时频道鉴权**：[realtime.py](file:///d:/oooo/oodr/services/api/src/alphalynx_api/routes/realtime.py) 强制校验用户仅能订阅 `user:{self}`、名下 `bot:{id}` 及套餐对应的 `radar:*` 频道。
- **管理端隔离**：`/api/admin/v1/*` 强制 RBAC 角色与权限依赖；`apps/admin` 中间件支持 `ADMIN_IP_ALLOWLIST` 与操作 2FA 校验。

### 3.3 限流、请求体限制、Webhook 验签与安全响应头

- **请求体大小限制**：[middleware.py](file:///d:/oooo/oodr/services/shared/src/alphalynx_shared/middleware.py) 中 `BodySizeLimitMiddleware` 在校验 `Content-Length` 同时流式统计请求字节，超过 `max_request_body_bytes`（默认 2 MiB）返回 `413`。
- **安全响应头**：`SecurityHeadersMiddleware` 注入 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: strict-origin-when-cross-origin`、`Permissions-Policy`、`Cross-Origin-Opener-Policy: same-origin`、`Content-Security-Policy`（API 为 `default-src 'none'; frame-ancestors 'none'`）、可选/生产自动启用的 `Strict-Transport-Security`，以及敏感路径 `Cache-Control: no-store`。
- **CORS 收敛**：显式枚举 `allow_methods` 与 `allow_headers`，移除通配符 `"*"`。
- **Webhook 签名校验**：NOWPayments IPN（有序 JSON HMAC-SHA512）、Stripe（HMAC-SHA256）、TradingView（`X-Lynx-Signature` HMAC-SHA256）以及 Telegram Bot Webhook（`X-Telegram-Bot-Api-Secret-Token` 常量时间比对）。

---

## 4. 前端安全 (`apps/web` 与 `apps/admin`)

- **安全响应头**：[apps/web/next.config.ts](file:///d:/oooo/oodr/apps/web/next.config.ts) 与 [apps/admin/next.config.ts](file:///d:/oooo/oodr/apps/admin/next.config.ts) 均关闭 `poweredByHeader`，并全局下发 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy`、`Permissions-Policy`、`Strict-Transport-Security` 与 `Content-Security-Policy`（禁止 `object-src`、`frame-ancestors` 与 `'unsafe-eval'`）。
- **XSS 防护**：全仓未使用 `dangerouslySetInnerHTML`、`eval()` 或直接 `innerHTML` 赋值；MDX 渲染器（[mdx.tsx](file:///d:/oooo/oodr/apps/web/src/lib/marketing/mdx.tsx)）对 `<a>` 标签强制协议白名单过滤，拦截 `javascript:` / `data:` 伪协议链接，外部链接附加 `rel="noopener noreferrer"`。
- **CSRF 与访问控制**：认证接口不依赖自动发送的明文 Cookie 凭证，采用显式 `Authorization: Bearer` 请求头与后台独立域名 `ADMIN_IP_ALLOWLIST`（[apps/admin/src/middleware.ts](file:///d:/oooo/oodr/apps/admin/src/middleware.ts)）。

---

## 5. 基础设施与容器加固 (`deploy/`)

- **网络隔离**：[deploy/docker-compose.yml](file:///d:/oooo/oodr/deploy/docker-compose.yml) 将 `postgres`、`redis`、`vault`、`prometheus`、`loki`、`engine` 隔离在 `internal: true` 的 `backend_internal` 网络，禁止向宿主机或公网映射 5432 / 6379 / 8200 等核心端口；仅 `nginx` 暴露 `80/443`。
- **非 root、只读根文件系统与最小权限**：
  - [Dockerfile.python](file:///d:/oooo/oodr/deploy/docker/Dockerfile.python) 与 [Dockerfile.next](file:///d:/oooo/oodr/deploy/docker/Dockerfile.next) 创建并使用 UID/GID `10001` 非特权用户 `alphalynx`。
  - 生产编排对业务与中间件容器启用 `read_only: true`、`cap_drop: [ALL]`、`security_opt: [no-new-privileges:true]` 与受限 `noexec,nosuid` `tmpfs`。
- **Redis 加固**：启用 `--requirepass`（从 `/run/secrets/redis_password` 注入）并重命名禁用 `FLUSHALL`、`FLUSHDB`、`CONFIG`。
- **Nginx 边缘防护**：[nginx.conf](file:///d:/oooo/oodr/deploy/nginx/nginx.conf) 关闭 `server_tokens`，限制 `client_max_body_size 2m`，配置多级 `limit_req_zone` 限流并封禁公网访问 `/metrics`。
- **Secrets 注入**：数据库密码、Redis 密码、JWT 密钥、Centrifugo 密钥均通过 Docker `secrets:`（`/run/secrets/*`）与 Vault 注入。

---

## 6. CI 依赖审计与 SAST 门禁

[.github/workflows/ci.yml](file:///d:/oooo/oodr/.github/workflows/ci.yml) 新增 `security-scans` 流水线作业：

- **Python 依赖漏洞扫描**：`pip-audit --strict`
- **Node/前端依赖漏洞扫描**：`pnpm audit --audit-level=high`
- **Python SAST**：`bandit -r services/shared/src services/api/src services/engine/src -ll -ii`
- **多语言 OWASP Top 10 SAST**：`semgrep scan --config p/python --config p/typescript --config p/owasp-top-ten --error services apps packages`

> 本地当前基线探测结果：`pnpm audit --audit-level=high` 检出 22 条（1 low / 15 moderate / 3 high / 3 critical），`pnpm audit --prod --audit-level=high` 检出 7 条（5 moderate / 2 high，主要是 Next.js 传递依赖 `postcss <= 8.5.17`，其余高危/严重项位于开发依赖 `vitest` / `tinypool` / `vite`）；建议后续在升级窗口将 `next`、`postcss` 与 `vitest` 升级至官方修复版本。本地环境未预装 `pip-audit`、`bandit`、`semgrep`，已全部配置至 CI 自动执行门禁。

---

## 7. 自动化安全测试覆盖 ([test_security_audit.py](file:///d:/oooo/oodr/services/api/tests/test_security_audit.py))

已编写并验证的自动化安全回归用例涵盖：

1. 日志脱敏（Structlog、`SensitiveDataLogFilter` 与 `scrub_sentry_event`）。
2. 主密钥（KEK）轮换（`dry-run`、正式重加密 DEK、幂等重跑、旧 KEK 失效校验）。
3. JWT `alg=none` / `RS256` 算法混淆拦截与过期拒绝。
4. Refresh Token 轮换重放检测、同族吊销与审计日志落库。
5. 跨用户越权 IDOR 验证（同租户下用户 A 访问用户 B 凭证、账户、机器人、控制指令、回测、实时私有频道、管理端均被拒绝）。
6. 422 参数校验与绑定响应不回显明文 `api_secret` / `passphrase`。
7. 超大请求体 `413` 拦截、安全响应头校验、SQL 注入参数化验证、Webhook 签名伪造拦截与登录限流 `429`。
