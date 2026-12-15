# Contributing to AlphaLynx

Thank you for contributing to AlphaLynx!

## Development Setup

1. Copy `.env.example` to `.env` and fill in your own PostgreSQL / Redis / API keys.
2. Start local infrastructure with `docker compose -f deploy/docker-compose.dev.yml up -d`.
3. Install dependencies and run tests:

```bash
pnpm install
pnpm typecheck
pnpm test
```

## Guidelines

- Never commit `.env`, API keys, private tokens, or exchange credentials.
- Run `pnpm typecheck && pnpm test` before opening a pull request.
- Keep trading risk checks (`LynxShield`) and envelope encryption boundaries intact.
