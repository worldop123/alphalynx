# One-click local production-parity startup script for AlphaLynx + Cloudflare Tunnel
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = "C:\Users\xloin\AppData\Local\Python\bin\python.exe"

Write-Host "[AlphaLynx] Starting infrastructure (Postgres, Redis, Vault, Centrifugo)..."
pm2 start "$Root\deploy\ecosystem.local.config.js" --only alphalynx-postgres,alphalynx-redis,alphalynx-vault,alphalynx-centrifugo
Start-Sleep -Seconds 3

Write-Host "[AlphaLynx] Initializing Vault KV v2 master key..."
& $Python "$Root\scripts\init_vault_secret.py"

Write-Host "[AlphaLynx] Starting full production stack (API, Engine, Workers, Web, Admin, Caddy, Observability, Cloudflared)..."
pm2 start "$Root\deploy\ecosystem.local.config.js"
pm2 save
pm2 list
