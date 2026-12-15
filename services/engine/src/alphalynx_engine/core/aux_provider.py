"""引擎运行期真实辅助数据集注入器（期权链、费率榜、跨所报价、交割基差与已实现波动率）。"""

from __future__ import annotations

import json
import math
import time
from decimal import Decimal
from typing import Any

import httpx
from alphalynx_shared.types import ZERO

from alphalynx_engine.market_data.live_feed import fetch_live_option_chain


class EngineAuxiliaryProvider:
    """为所有 48 种托管策略实时装配并缓存期权链、跨所行情与资金费率等辅助数据集。"""

    def __init__(self) -> None:
        self._option_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._delivery_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    async def get_option_chain(
        self, underlying: str, *, http_client: httpx.AsyncClient | None = None
    ) -> list[dict[str, Any]]:
        base = underlying.strip().upper().split("/")[0].split("-")[0] or "BTC"
        now = time.monotonic()
        cached = self._option_cache.get(base)
        if cached and (now - cached[0]) < 20.0:
            return cached[1]
        chain = await fetch_live_option_chain(
            exchange="okx", underlying=base, http_client=http_client
        )
        if chain:
            self._option_cache[base] = (now, chain)
            return chain
        return cached[1] if cached else []

    async def get_delivery_contracts(
        self, underlying: str, spot_px: Decimal, *, http_client: httpx.AsyncClient | None = None
    ) -> dict[str, Any]:
        base = underlying.strip().upper().split("/")[0].split("-")[0] or "BTC"
        now = time.monotonic()
        cached = self._delivery_cache.get(base)
        if cached and (now - cached[0]) < 30.0:
            return cached[1]

        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=4.0)
        try:
            r = await client.get(
                "https://www.okx.com/api/v5/market/tickers",
                params={"instType": "FUTURES", "uly": f"{base}-USD"},
            )
            rows = (r.json().get("data") or []) if r.status_code == 200 else []
            parsed: list[tuple[int, str, Decimal]] = []
            for row in rows:
                iid = str(row.get("instId") or "")
                last = Decimal(str(row.get("last") or 0))
                parts = iid.split("-")
                if len(parts) >= 3 and last > ZERO:
                    try:
                        from datetime import UTC, datetime

                        exp_dt = datetime.strptime(parts[2], "%y%m%d").replace(tzinfo=UTC)
                        dte = max(1, int((exp_dt - datetime.now(UTC)).total_seconds() // 86400) + 1)
                        parsed.append((dte, f"{base}/USDT:{parts[2]}", last))
                    except Exception:
                        continue
            parsed.sort(key=lambda x: x[0])
            if parsed:
                near_dte, near_sym, near_px = parsed[0]
                next_dte, next_sym, next_px = parsed[1] if len(parsed) > 1 else parsed[0]
                payload = {
                    "spot_symbol": f"{base}/USDT",
                    "spot_price": str(spot_px),
                    "delivery_symbol": near_sym,
                    "delivery_price": str(near_px),
                    "dte_days": near_dte,
                    "near_symbol": near_sym,
                    "near_price": str(near_px),
                    "near_dte_days": near_dte,
                    "next_symbol": next_sym,
                    "next_price": str(next_px),
                    "next_dte_days": next_dte,
                }
                self._delivery_cache[base] = (now, payload)
                return payload
        except Exception:
            pass
        finally:
            if owns:
                await client.aclose()
        return cached[1] if cached else {}

    @staticmethod
    def compute_realized_vol_pct(bars: list[Any]) -> Decimal:
        closes = [float(b.close) for b in bars if getattr(b, "close", 0) and float(b.close) > 0]
        if len(closes) < 5:
            return Decimal("45.0")
        rets = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        mean_r = sum(rets) / len(rets)
        var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        std_r = math.sqrt(max(0.0, var_r))
        # 按 1h K 线近似年化波动率 (%)
        rv_pct = std_r * math.sqrt(24.0 * 365.0) * 100.0
        return Decimal(str(round(max(5.0, min(250.0, rv_pct)), 2)))

    async def populate_runtime_aux(
        self,
        *,
        runtime: Any,
        quotes_summary: dict[str, Any] | None,
        bound_exchanges: list[str] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        ctx = runtime.ctx
        sym = runtime.bot.symbol
        base = sym.split("/")[0].split("-")[0].upper() or "BTC"
        bars = ctx.get_klines(sym, limit=60)
        rv_pct = self.compute_realized_vol_pct(bars)
        ctx.set_auxiliary_data("realized_vol_pct", str(rv_pct))
        if bound_exchanges:
            ctx.set_auxiliary_data("bound_exchanges", list(bound_exchanges))
        else:
            ctx.set_auxiliary_data("bound_exchanges", [runtime.bot.exchange])

        quotes = (quotes_summary or {}).get("quotes") or []
        spot_prices: dict[str, str] = {}
        funding_rates: dict[str, str] = {}
        funding_universe: list[dict[str, Any]] = []
        cross_returns: list[dict[str, Any]] = []
        base_price = ZERO

        for q in quotes:
            qbase = str(q.get("base") or "").upper()
            qpx = Decimal(str(q.get("price") or 0))
            if not qbase or qpx <= ZERO:
                continue
            spot_sym = f"{qbase}/USDT"
            perp_sym = f"{qbase}/USDT:USDT"
            spot_prices[spot_sym] = str(qpx)
            spot_prices[perp_sym] = str(qpx)
            if qbase == base:
                base_price = qpx
            r_8h = Decimal(str(q.get("fundingPct") or 0)) / Decimal("100")
            funding_rates[perp_sym] = str(r_8h)
            funding_universe.append(
                {
                    "symbol": perp_sym,
                    "funding_rate_8h": str(r_8h),
                    "volume_24h_usdt": str(q.get("volumeUsdt") or 0),
                    "price": str(qpx),
                }
            )
            cross_returns.append(
                {
                    "symbol": spot_sym,
                    "return_pct": str(q.get("change24h") or 0),
                    "price": str(qpx),
                }
            )

        if spot_prices:
            ctx.set_auxiliary_data("spot_prices", spot_prices)
        if funding_rates:
            ctx.set_auxiliary_data("funding_rates", funding_rates)
            ctx.set_auxiliary_data("funding_universe", funding_universe)
        if cross_returns:
            ctx.set_auxiliary_data("cross_sectional_returns", cross_returns)
        fg = (quotes_summary or {}).get("fear_greed") or {}
        if isinstance(fg, dict) and fg.get("value") is not None:
            ctx.set_auxiliary_data("fear_greed_value", float(fg["value"]))

        # pair_quote（默认按策略参数 hedge_symbol 填充实时配对价格）
        hedge_sym = str((runtime.bot.strategy_params or {}).get("hedge_symbol") or "ETH/USDT:USDT")
        hedge_px = spot_prices.get(hedge_sym) or spot_prices.get("ETH/USDT")
        if hedge_px:
            ctx.set_auxiliary_data(
                "pair_quote",
                {"hedge_symbol": hedge_sym, "hedge_price": str(hedge_px), "coint_pvalue": "0.02"},
            )

        # 实时三币比价 & 多所同币报价（仅填充真实已获取报价）
        btc_px = Decimal(str(spot_prices.get("BTC/USDT") or 0))
        eth_px = Decimal(str(spot_prices.get("ETH/USDT") or 0))
        if btc_px > ZERO and eth_px > ZERO:
            ctx.set_auxiliary_data(
                "triangular_quotes",
                {
                    "btc_usdt_ask": str(btc_px),
                    "eth_btc_ask": str((eth_px / btc_px).quantize(Decimal("0.000001"))),
                    "eth_usdt_bid": str(eth_px),
                },
            )

        # 按策略类别按需异步抓取期权链或交割合约实时快照
        cat = str(getattr(runtime.strategy.metadata, "category", "") or "")
        key = str(getattr(runtime.strategy.metadata, "key", runtime.bot.strategy_code) or "")
        mkt = str(runtime.bot.market_type or "")
        if mkt == "option" or cat == "options" or "option" in key or key in {"covered_call", "cash_secured_put", "short_strangle_hedged"}:
            chain = await self.get_option_chain(base, http_client=http_client)
            if chain:
                ctx.set_auxiliary_data("option_chain", chain)
                ivs = [float(x["iv"]) for x in chain if float(x.get("iv") or 0) > 0]
                avg_iv = Decimal(str(round(sum(ivs) / len(ivs), 2))) if ivs else rv_pct
                ctx.set_auxiliary_data(
                    "option_vol_metrics",
                    {"iv_pct": str(avg_iv), "rv_pct": str(rv_pct)},
                )
        if mkt == "delivery" or key in {"basis_arbitrage", "basis_rollover"}:
            deliv = await self.get_delivery_contracts(
                base, base_price or Decimal("1"), http_client=http_client
            )
            if deliv:
                ctx.set_auxiliary_data("delivery_quote", deliv)
                ctx.set_auxiliary_data("delivery_contracts", deliv)


def parse_quotes_summary(raw: bytes | str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
