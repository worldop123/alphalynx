const fs = require("fs");
const path = require("path");

const ROOT = path.resolve(__dirname, "..");
const RUNTIME = path.join(ROOT, "deploy", "local_runtime");
const TOOLS = path.join(RUNTIME, "tools");
const CONF = path.join(RUNTIME, "conf");
const DATA = path.join(RUNTIME, "data");
const SECRETS = path.join(ROOT, "deploy", "secrets");
const PYTHON = "C:\\Users\\xloin\\AppData\\Local\\Python\\bin\\python.exe";
const PG_BIN = "C:\\Program Files\\PostgreSQL\\16\\bin\\postgres.exe";
const PNPM_NODE = "C:\\Program Files\\nodejs\\node.exe";

function readSecret(name) {
  return fs.readFileSync(path.join(SECRETS, name), "utf8").trim();
}

function parseDotEnv(filePath) {
  const out = {};
  if (!fs.existsSync(filePath)) return out;
  for (const raw of fs.readFileSync(filePath, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const idx = line.indexOf("=");
    if (idx <= 0) continue;
    const k = line.slice(0, idx).trim();
    let v = line.slice(idx + 1).trim();
    if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
      v = v.slice(1, -1);
    }
    out[k] = v;
  }
  return out;
}

const envVars = {
  ...parseDotEnv(path.join(ROOT, ".env")),
  NO_PROXY: "127.0.0.1,localhost,::1",
  no_proxy: "127.0.0.1,localhost,::1",
};
const vaultToken = readSecret("vault_token.txt");
const tunnelToken = readSecret("cf_tunnel_token.txt");

module.exports = {
  apps: [
    {
      name: "alphalynx-postgres",
      script: PG_BIN,
      args: ["-D", path.join(DATA, "pgdata"), "-p", "5433", "-h", "127.0.0.1"],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-redis",
      script: path.join(TOOLS, "redis", "redis-server.exe"),
      args: [path.join(CONF, "redis.conf")],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-vault",
      script: path.join(TOOLS, "vault", "vault.exe"),
      args: ["server", "-dev", "-dev-listen-address=127.0.0.1:8200", `-dev-root-token-id=${vaultToken}`],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-centrifugo",
      script: path.join(TOOLS, "centrifugo", "centrifugo.exe"),
      args: ["-c", path.join(CONF, "centrifugo.json")],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-prometheus",
      script: path.join(TOOLS, "prometheus", "prometheus-3.17.0.windows-amd64", "prometheus.exe"),
      args: [
        `--config.file=${path.join(CONF, "prometheus.yml")}`,
        `--storage.tsdb.path=${path.join(DATA, "prometheus")}`,
        "--web.listen-address=127.0.0.1:9090",
      ],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-alertmanager",
      script: path.join(TOOLS, "alertmanager", "alertmanager-0.35.1.windows-amd64", "alertmanager.exe"),
      args: [
        `--config.file=${path.join(CONF, "alertmanager.yml")}`,
        `--storage.path=${path.join(DATA, "alertmanager")}`,
        "--web.listen-address=127.0.0.1:9093",
      ],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-loki",
      script: path.join(TOOLS, "loki", "loki-windows-amd64.exe"),
      args: [`-config.file=${path.join(CONF, "loki.yml")}`],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-promtail",
      script: path.join(TOOLS, "promtail", "promtail-windows-amd64.exe"),
      args: [`-config.file=${path.join(CONF, "promtail.yml")}`],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-grafana",
      script: path.join(TOOLS, "grafana", "grafana-v11.3.0", "bin", "grafana-server.exe"),
      args: [
        `--homepath=${path.join(TOOLS, "grafana", "grafana-v11.3.0")}`,
        "cfg:server.http_addr=127.0.0.1",
        "cfg:server.http_port=3002",
        `cfg:paths.provisioning=${path.join(CONF, "grafana", "provisioning")}`,
      ],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-caddy",
      script: path.join(TOOLS, "caddy", "caddy.exe"),
      args: ["run", "--config", path.join(CONF, "Caddyfile")],
      interpreter: "none",
      autorestart: true,
    },
    {
      name: "alphalynx-api",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "uvicorn", "alphalynx_api.main:app", "--host", "127.0.0.1", "--port", "8000", "--workers", "2"],
      interpreter: "none",
      env: envVars,
      autorestart: true,
    },
    {
      name: "alphalynx-engine-worker",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "alphalynx_engine.services", "engine-worker", "--port", "8090"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-engine-worker" },
      autorestart: true,
    },
    {
      name: "alphalynx-market-data",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "alphalynx_engine.services", "market-data", "--port", "8091"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-market-data" },
      autorestart: true,
    },
    {
      name: "alphalynx-streams",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "alphalynx_engine.services", "streams", "--port", "8092"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-streams" },
      autorestart: true,
    },
    {
      name: "alphalynx-pnl",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "alphalynx_engine.services", "pnl", "--port", "8093"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-pnl" },
      autorestart: true,
    },
    {
      name: "alphalynx-radar",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "alphalynx_engine.services", "radar", "--port", "8094"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-radar" },
      autorestart: true,
    },
    {
      name: "alphalynx-publisher",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "alphalynx_engine.services", "publisher", "--port", "8095"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-publisher" },
      autorestart: true,
    },
    {
      name: "alphalynx-arq-worker",
      cwd: ROOT,
      script: PYTHON,
      args: ["-m", "arq", "alphalynx_engine.backtest.worker.WorkerSettings"],
      interpreter: "none",
      env: { ...envVars, ALPHALYNX_SERVICE_NAME: "alphalynx-arq-worker" },
      autorestart: true,
    },
    {
      name: "alphalynx-web",
      cwd: path.join(ROOT, "apps", "web"),
      script: PNPM_NODE,
      args: ["node_modules/next/dist/bin/next", "start", "-p", "3000", "-H", "127.0.0.1"],
      interpreter: "none",
      env: {
        PORT: "3000",
        NEXT_PUBLIC_API_BASE_URL: envVars.NEXT_PUBLIC_API_BASE_URL,
        NEXT_PUBLIC_CENTRIFUGO_WS_URL: envVars.NEXT_PUBLIC_CENTRIFUGO_WS_URL,
        API_INTERNAL_URL: "http://127.0.0.1:8000",
        ENGINE_INTERNAL_URL: "http://127.0.0.1:8090",
      },
      autorestart: true,
    },
    {
      name: "alphalynx-admin",
      cwd: path.join(ROOT, "apps", "admin"),
      script: PNPM_NODE,
      args: ["node_modules/next/dist/bin/next", "start", "-p", "3001", "-H", "127.0.0.1"],
      interpreter: "none",
      env: {
        PORT: "3001",
        NEXT_PUBLIC_API_BASE_URL: envVars.NEXT_PUBLIC_API_BASE_URL,
        NEXT_PUBLIC_CENTRIFUGO_WS_URL: envVars.NEXT_PUBLIC_CENTRIFUGO_WS_URL,
      },
      autorestart: true,
    },
    {
      name: "alphalynx-cloudflared",
      script: path.join(RUNTIME, "bin", "cloudflared.exe"),
      args: ["tunnel", "--protocol", "quic", "--edge-ip-version", "4", "--no-autoupdate", "run", "--token", tunnelToken],
      interpreter: "none",
      autorestart: true,
    },
  ],
};
