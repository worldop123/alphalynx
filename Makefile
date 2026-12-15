.PHONY: dev dev-down dev-logs migrate seed-datahub lint typecheck test sdk-gen

# 一条命令启动全部开发容器（PostgreSQL/TimescaleDB、Redis、Centrifugo、API、Engine、Web、Admin、Nginx）
dev:
	docker compose -f deploy/docker-compose.dev.yml up -d --build

dev-down:
	docker compose -f deploy/docker-compose.dev.yml down

dev-logs:
	docker compose -f deploy/docker-compose.dev.yml logs -f

# 执行 Alembic 数据库迁移（含 PostgreSQL RLS 策略）
migrate:
	cd services/shared && uv run alembic upgrade head

# 一键导入 DataHub 2.0 冷启动数据包（主流币+已下架币历史/5大黑天鹅包/全景指标）
seed-datahub:
	PYTHONPATH=services/shared/src:services/engine/src python -m alphalynx_engine.datahub.seed_pack

lint:
	uv run ruff check services/shared services/api services/engine
	pnpm lint

typecheck:
	uv run mypy --strict services/shared/src
	MYPYPATH=services/shared/src uv run mypy --strict services/api/src
	MYPYPATH=services/shared/src uv run mypy --strict services/engine/src
	pnpm typecheck

test:
	uv run --package alphalynx-shared pytest services/shared/tests -v
	uv run --package alphalynx-api pytest services/api/tests -v
	uv run --package alphalynx-engine pytest services/engine/tests -v
	pnpm test

sdk-gen:
	pnpm --filter @alphalynx/sdk generate
