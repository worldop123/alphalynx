# AlphaLynx · 灵犀 — 交易所官方接口与模拟环境规范 (`docs/exchanges.md`)

> 本文档依据各交易所最新官方文档核对整理，作为 `services/engine` 交易所适配层 `live` / `demo` / `testnet` 环境路由、HTTP 请求头、WebSocket 地址、统一账户保证金、理财 API 与权限检测的权威配置依据。

---

## 1. OKX（API v5 统一账户 + 余币宝理财）

| 环境 (`env`)     | REST Base URL                                         | Public WebSocket                   | Private WebSocket                   | Business WebSocket                   | 必传请求头 / 鉴权说明                                                                        |
| ---------------- | ----------------------------------------------------- | ---------------------------------- | ----------------------------------- | ------------------------------------ | -------------------------------------------------------------------------------------------- |
| `live`           | `https://www.okx.com`（或 `https://openapi.okx.com`） | `wss://ws.okx.com/ws/v5/public`    | `wss://ws.okx.com/ws/v5/private`    | `wss://ws.okx.com/ws/v5/business`    | 已退役 `8443` 端口，统一使用标准 `443`                                                       |
| `demo`（模拟盘） | `https://www.okx.com`                                 | `wss://wspap.okx.com/ws/v5/public` | `wss://wspap.okx.com/ws/v5/private` | `wss://wspap.okx.com/ws/v5/business` | REST 必须带 `x-simulated-trading: 1`；WS 使用独立 `wspap.okx.com` 域名，需使用模拟盘专用 Key |

- **统一账户、期权与理财接口**：
  - 统一账户配置与权限探测：`GET /api/v5/account/config`（`acctLv` 1~4 支持 `portfolio_margin`，`perm` 含 `read_only` / `trade` / `withdraw`）。
  - 账户风险与保证金：`GET /api/v5/account/balance`（返回 `mgnRatio`、`totalEq`、`availEq`、`mmr`、`imr`）。
  - 持仓模式 / 杠杆 / 改单：`POST /api/v5/account/set-position-mode`、`POST /api/v5/account/set-leverage`、`POST /api/v5/trade/amend-order`。
  - 期权链与 Greeks：`GET /api/v5/public/opt-summary?uly=BTC-USD`。
  - **余币宝活期理财（Simple Earn / Savings）**：
    - 查询理财持仓余额：`GET /api/v5/finance/savings/balance?ccy=USDT`
    - 申购与赎回：`POST /api/v5/finance/savings/purchase-redemption`（`side`: `purchase` / `redempt`、`amt`、`rate`）

---

## 2. Binance（现货 / U本位 / 币本位 / 期权 / PAPI 统一账户 / Simple Earn）

| 业务线                         | `live` REST Base           | `live` WS Base                        | `demo` REST / WS                                                   | `testnet` REST / WS                                                     | 说明                                                                                                   |
| ------------------------------ | -------------------------- | ------------------------------------- | ------------------------------------------------------------------ | ----------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------ |
| **Spot (`/api`)**              | `https://api.binance.com`  | `wss://stream.binance.com:9443`       | `https://demo-api.binance.com` / `wss://demo-stream.binance.com`   | `https://testnet.binance.vision` / `wss://stream.testnet.vision`        | Spot Testnet 与 Demo Trading 均使用独立测试/模拟 Key                                                   |
| **USD-M Futures (`/fapi`)**    | `https://fapi.binance.com` | `wss://fstream.binance.com`           | `https://demo-fapi.binance.com` / `wss://demo-fstream.binance.com` | `https://testnet.binancefuture.com` / `wss://fstream.binancefuture.com` | `/fapi/v1/leverage`、`/fapi/v1/marginType`、`/fapi/v1/positionSide/dual`                               |
| **COIN-M Futures (`/dapi`)**   | `https://dapi.binance.com` | `wss://dstream.binance.com`           | `https://demo-dapi.binance.com` / `wss://demo-dstream.binance.com` | `https://testnet.binancefuture.com` / `wss://dstream.binancefuture.com` | 支持交割与币本位永续                                                                                   |
| **European Options (`/eapi`)** | `https://eapi.binance.com` | `wss://nbstream.binance.com/eoptions` | `https://testnet.binancefuture.com`                                | `https://testnet.binancefuture.com`                                     | 原生 REST `/eapi/v1/mark`（含 Greeks）、`/eapi/v1/exchangeInfo`、`/eapi/v1/order`、`/eapi/v1/position` |
| **Portfolio Margin (`/papi`)** | `https://papi.binance.com` | `wss://fstream.binance.com/pm`        | `https://testnet.binancefuture.com`                                | `https://testnet.binancefuture.com`                                     | 统一账户 `/papi/v1/balance`、`/papi/v1/account`（`uniMMR`、`accountEquity`、`accountMaintMargin`）     |

- **权限探测**：
  - 实盘：`GET /sapi/v1/account/apiRestrictions`（校验 `enableReading`、`enableSpotAndMarginTrading`/`enableFutures`、`enableWithdrawals == false`）。
  - 测试网/模拟盘：`/sapi` 端点不开放，改用 `/api/v3/account` 或 `/fapi/v2/account` 验证连通性。
- **Simple Earn 活期理财（SAPI）**：
  - 产品列表：`GET /sapi/v1/simple-earn/flexible/list`
  - 活期申购：`POST /sapi/v1/simple-earn/flexible/subscribe`
  - 活期赎回：`POST /sapi/v1/simple-earn/flexible/redeem`
  - 理财持仓：`GET /sapi/v1/simple-earn/flexible/position`

---

## 3. Bybit（API v5 统一交易账户 UTA）

| 环境 (`env`) | REST Base URL                   | Public WS (`spot` / `linear` / `inverse` / `option`)  | Private WS                                  | 说明                                                                                    |
| ------------ | ------------------------------- | ----------------------------------------------------- | ------------------------------------------- | --------------------------------------------------------------------------------------- |
| `live`       | `https://api.bybit.com`         | `wss://stream.bybit.com/v5/public/{category}`         | `wss://stream.bybit.com/v5/private`         | V5 统一接口（HMAC-SHA256 请求头 `X-BAPI-API-KEY` / `X-BAPI-SIGN` / `X-BAPI-TIMESTAMP`） |
| `demo`       | `https://api-demo.bybit.com`    | `wss://stream.bybit.com/v5/public/{category}`         | `wss://stream-demo.bybit.com/v5/private`    | Demo 公共行情复用主网，私有流走 `stream-demo.bybit.com`，需在主网 Demo 模式生成专用 Key |
| `testnet`    | `https://api-testnet.bybit.com` | `wss://stream-testnet.bybit.com/v5/public/{category}` | `wss://stream-testnet.bybit.com/v5/private` | 独立测试网账户与盘口                                                                    |

- **UTA 统一账户与交易核心接口**：
  - 统一钱包余额与维持保证金率：`GET /v5/account/wallet-balance?accountType=UNIFIED`（返回 `totalEquity`、`totalAvailableBalance`、`totalInitialMargin`、`totalMaintenanceMargin`、`accountIMRate`、`accountMMRate`）。
  - 抵押品信息：`GET /v5/account/collateral-info`。
  - 权限校验：`GET /v5/user/query-api`（严格检测 `permissions.Wallet` 不得含 `withdraw`）。
  - 交易下单 / 改单 / 撤单 / 持仓：`POST /v5/order/create`、`POST /v5/order/amend`、`POST /v5/order/cancel`、`GET /v5/order/realtime`、`GET /v5/position/list`、`POST /v5/position/set-leverage`、`POST /v5/position/switch-mode`。
  - 期权链：`category=option` 下行权与 ticker 含 Greeks（`delta` / `gamma` / `theta` / `vega` / `markIv`）。

---

## 4. Bitget（API v2 + Simple Earn）

| 环境 (`env`)     | REST Base URL            | Public WS                             | Private WS                             | 必传请求头 / 说明                                                     |
| ---------------- | ------------------------ | ------------------------------------- | -------------------------------------- | --------------------------------------------------------------------- |
| `live`           | `https://api.bitget.com` | `wss://ws.bitget.com/v2/ws/public`    | `wss://ws.bitget.com/v2/ws/private`    | 需每 30s 发送心跳 `ping`；签名为 Base64(HMAC-SHA256)                  |
| `demo`（模拟盘） | `https://api.bitget.com` | `wss://wspap.bitget.com/v2/ws/public` | `wss://wspap.bitget.com/v2/ws/private` | REST 必须携带 `paptrading: 1` 请求头，并使用 Bitget 模拟盘专用 API Key |

- **核心接口说明**：
  - 权限与账户信息：`GET /api/v2/spot/account/info`（校验 `authorities` 不含 `withdraw`）。
  - 现货 / 合约下单与持仓：`/api/v2/spot/trade/*`、`/api/v2/mix/order/*`、`/api/v2/mix/position/all-position`。
  - **Simple Earn 理财（V2）**：`/api/v2/earn/...` 支持产品列表、灵活/定期申购与赎回、持仓余额查询。

---

## 5. Gate.io（API v4 现货 / 合约测试网 / 期权）

| 环境 (`env`)          | REST Base URL                        | WebSocket Base                              | 说明                                                                   |
| --------------------- | ------------------------------------ | ------------------------------------------- | ---------------------------------------------------------------------- |
| `live`                | `https://api.gateio.ws/api/v4`       | `wss://api.gateio.ws/ws/v4/`                | 通用 REST 前缀（现货、杠杆、期权、钱包；HMAC-SHA512 鉴权头 `KEY`/`SIGN`/`Timestamp`） |
| `live`（Futures 专线）| `https://fx-api.gateio.ws/api/v4`    | `wss://fx-ws.gateio.ws/v4/ws/usdt`          | 合约高性能直连域名                                                     |
| `testnet`（合约模拟） | `https://fx-api-testnet.gateio.ws/api/v4` | `wss://fx-ws-testnet.gateio.ws/v4/ws/usdt` | 合约测试网（`/futures/{settle}/contracts`、`/accounts`、`/positions`、`/orders`） |

- **核心接口说明**：
  - 合约路由参数 `{settle}`：`usdt` / `btc`。
  - 个人费率与 VIP 等级：`GET /wallet/fee`；总资产：`GET /wallet/total_balance`。
  - 期权接口：`/options/underlyings`、`/options/contracts`、`/options/order_book`、`/options/orders`（支持 `PUT /options/orders/{order_id}` 改单）、`/options/accounts`。

---

## 6. Deribit（API v2 JSON-RPC 2.0 期权与组合保证金）

| 环境 (`env`) | REST Base URL                     | WebSocket (Public & Private JSON-RPC 2.0) | 说明                                    |
| ------------ | --------------------------------- | ----------------------------------------- | --------------------------------------- |
| `live`       | `https://www.deribit.com/api/v2`  | `wss://www.deribit.com/ws/api/v2`         | 期权与永续主力接口，原生返回完整 Greeks |
| `testnet`    | `https://test.deribit.com/api/v2` | `wss://test.deribit.com/ws/api/v2`        | 官方测试网，支持期权链与全功能模拟      |

- **核心接口说明**：
  - 期权链与 Greeks：`public/get_instruments`（`kind=option`）+ `public/get_book_summary_by_currency`（原生返回 `mark_price`、`implied_volatility`、`greeks`）。
  - 组合保证金（Portfolio Margin S:PM / X:PM）：`private/get_account_summary?extended=true`（返回 `portfolio_margining_enabled`、`equity`、`margin_balance`、`initial_margin`、`maintenance_margin`、`options_delta` 等）与压力推演 `private/simulate_portfolio`。
  - 私有流频道：`user.portfolio.{currency}`。

---

## 7. Hyperliquid（链上永续 DEX · 仅授权交易 Agent / API Wallet）

| 环境 (`env`) | REST Base URL                          | WebSocket URL                              | 安全鉴权约束                                                                                   |
| ------------ | -------------------------------------- | ------------------------------------------ | ---------------------------------------------------------------------------------------------- |
| `live`       | `https://api.hyperliquid.xyz`          | `wss://api.hyperliquid.xyz/ws`             | 公共只读查询 `POST /info`；交易写操作 `POST /exchange` 使用已授权的 **Agent / API Wallet** EIP-712 签名 |
| `testnet`    | `https://api.hyperliquid-testnet.xyz`  | `wss://api.hyperliquid-testnet.xyz/ws`     | Testnet 测试网交互，支持提前 `approveAgent` 授权测试网 API 钱包                                |

- **不可逾越的安全规范**：
  - **严禁要求或接收用户主钱包助记词或主钱包私钥**。平台仅接收 `wallet_address`（主钱包公开地址 `0x...`）与在 Hyperliquid 官方页面通过 `approveAgent` 签发授权的**独立只交易 Agent/API Wallet 私钥**。
  - Hyperliquid Agent Wallet 协议层天然**不具备任何链上提现/外部转账权限**（`withdraw = false`），平台绑定时调用 `POST /info`（`type: "extraAgents"`）校验 Agent 授权状态并拦截任何疑似助记词输入。
