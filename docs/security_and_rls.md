# AlphaLynx · 灵犀 — 安全基线与多租户隔离架构

## 1. API Key 信封加密（AES-256-GCM）

- 平台**不托管任何资金**，所有绑定至平台的交易所 API Key **只允许读取与交易权限**，存在提现权限的 Key 在绑定校验阶段直接拒绝。
- **双层信封加密**：
  1. 每次加密凭证时生成随机 256-bit 数据加密密钥（DEK）。
  2. 使用 AES-256-GCM 配合关联认证数据（AAD，包含 `tenant_id:user_id:credential_id`）加密凭证 JSON 载荷（`api_key`、`api_secret`、`passphrase`）。
  3. 从主密钥提供方（HashiCorp Vault / 环境变量 KMS / 开发环境本地密钥文件）获取 256-bit 主密钥（KEK），再用 AES-256-GCM 加密 DEK。
  4. 数据库仅存储版本号 `key_id`、加密后的 DEK、密文载荷及不可逆的 HMAC-SHA256 指纹（用于去重）。
- **零明文原则**：`EncryptedEnvelope`、`ExchangeCredential` 模型及日志过滤器均屏蔽敏感字段，确保异常堆栈、日志和响应中永不出现明文凭证。

## 2. PostgreSQL Row-Level Security (RLS) 多租户兜底

- 所有多租户业务表均包含 `tenant_id` 与 `user_id` 字段。
- 数据库启用 `ENABLE ROW LEVEL SECURITY` 与 `FORCE ROW LEVEL SECURITY`。
- 应用层使用无 `SUPERUSER` 且无 `BYPASSRLS` 权限的 `alphalynx_app` 角色连接数据库。
- 每次事务开始时通过 `set_rls_context(session, tenant_id, user_id)` 注入：
  ```sql
  SET LOCAL app.current_tenant_id = '<tenant-uuid>';
  SET LOCAL app.current_user_id = '<user-uuid>';
  ```
- 若未注入上下文，`current_setting('app.current_tenant_id', true)` 返回空，RLS 策略默认拒绝任何跨租户读写（Fail-Closed）。
