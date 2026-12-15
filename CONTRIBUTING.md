# Contributing to AlphaLynx / 参与贡献指南

**English** | [中文](#中文指南)

Thank you for contributing to AlphaLynx!

## Development Setup

1. Copy `.env.example` to `.env` (or run `python3 scripts/setup_local_prod_env.py`) and configure local database / Redis / optional API keys.
2. Start local infrastructure via `docker compose -f deploy/docker-compose.dev.yml up -d`.
3. Install dependencies and run verification checks:

```bash
pnpm install
pnpm typecheck
pnpm test
pnpm lint

make lint
make typecheck
make test
```

## Guidelines

- **Zero Secrets in Git**: Never commit `.env`, API keys, private tokens, or exchange credentials.
- **Verification**: Run `pnpm typecheck && pnpm test` (and relevant Python `make lint` / `make test` targets) before opening a pull request.
- **Security Boundaries**: Keep `LynxShield` pre-trade risk verification, PostgreSQL Row-Level Security (`rls.py`), withdrawal permission checks, and KMS/AES-256-GCM envelope encryption boundaries intact.

---

## 中文指南

感谢你对 AlphaLynx 的关注与贡献！

### 本地开发环境准备

1. 复制 `.env.example` 为 `.env`（或运行 `python3 scripts/setup_local_prod_env.py`），按需配置本地 PostgreSQL / Redis 与可选外部接口密钥。
2. 启动基础容器依赖：`docker compose -f deploy/docker-compose.dev.yml up -d`。
3. 安装依赖并运行前后端检查：

```bash
pnpm install
pnpm typecheck
pnpm test
pnpm lint

make lint
make typecheck
make test
```

### 提交规范

- **严禁提交密钥**：切勿在代码、脚本、日志或提交记录中夹带 `.env`、个人 API Key、Token 或交易所凭证。
- **提交前自测**：发起 Pull Request 前请确认 `pnpm typecheck && pnpm test` 以及对应后端 `make lint` / `make test` 通过。
- **守住风控与安全边界**：不得绕过 `LynxShield` 预交易风控审查、PostgreSQL RLS 行级多租户隔离、提现权限禁用校验及 KMS + AES-256-GCM 信封加密机制。
