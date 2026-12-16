"use client";

import { Badge, PnLText, PriceText, SimulationBadge, TickerNumber } from "@alphalynx/ui";
import { resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import { motion, useReducedMotion } from "framer-motion";
import { ArrowRight, Bot, Cpu, Lock, Radar, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { MARKETING_COPY } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

const DEMO_PATH_POINTS = [
  "M 0 88",
  "L 34 80",
  "L 68 83",
  "L 102 68",
  "L 136 62",
  "L 170 66",
  "L 204 49",
  "L 238 42",
  "L 272 28",
  "L 306 32",
  "L 340 16",
].join(" ");

/**
 * 落地页 Hero 区块：粒子/网格光晕与猞猁雷达扫描光圈 + 右侧跳动演示仪表盘（明确标注"演示数据"）。
 */
export function HeroSection(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];
  const reduced = useReducedMotion();

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [liveBtcPrice, setLiveBtcPrice] = useState<number>(0);
  const [liveBtcChg, setLiveBtcChg] = useState<number>(0);
  const [liveEthPrice, setLiveEthPrice] = useState<number>(0);
  const [liveEthFunding, setLiveEthFunding] = useState<number>(0);
  const [topOpp, setTopOpp] = useState<{ symbol: string; score: number; summary: string } | null>(null);
  const [bubbleIndex, setBubbleIndex] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const base = resolveRuntimeApiOrigin();
    void Promise.allSettled([
      fetch(`${base}/api/v1/market-data/quotes`, { cache: "no-store" }).then((r) => (r.ok ? r.json() : null)),
      fetch(`${base}/api/v1/realtime/public-radar-preview`, { cache: "no-store" }).then((r) =>
        r.ok ? r.json() : null
      ),
    ]).then(([qRes, rRes]) => {
      if (cancelled) return;
      if (qRes.status === "fulfilled" && qRes.value?.data?.quotes) {
        const quotes = qRes.value.data.quotes as Array<{
          base?: string;
          price?: number;
          change24h?: number;
          fundingPct?: number;
        }>;
        const btc = quotes.find((q) => q.base === "BTC");
        const eth = quotes.find((q) => q.base === "ETH");
        if (btc?.price) setLiveBtcPrice(btc.price);
        if (typeof btc?.change24h === "number") setLiveBtcChg(btc.change24h);
        if (eth?.price) setLiveEthPrice(eth.price);
        if (typeof eth?.fundingPct === "number") setLiveEthFunding(eth.fundingPct);
      }
      if (rRes.status === "fulfilled" && Array.isArray(rRes.value?.data?.opportunities) && rRes.value.data.opportunities[0]) {
        const o = rRes.value.data.opportunities[0] as { symbol?: string; score?: string | number; ai_summary?: string };
        setTopOpp({
          symbol: String(o.symbol ?? "BTC/USDT:USDT"),
          score: Number(o.score ?? 0),
          summary: String(o.ai_summary ?? ""),
        });
      }
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const decisionBubbles = [
    {
      agent: "Lynx Council · CDO",
      text: liveBtcPrice > 0
        ? `BTC/USDT 实时参考价 $${liveBtcPrice.toLocaleString()} (24h ${liveBtcChg >= 0 ? "+" : ""}${liveBtcChg.toFixed(2)}%) → 送审 Lynx Shield`
        : "正在连接公开实时行情流，核验结构化入场信号 → 送审 Lynx Shield",
      status: "SHIELD ALLOW",
    },
    {
      agent: "Lynx Shield · 风控门禁",
      text: "全天候实时追踪账户回撤与单笔风险预算，自动补齐交易所端原生止损单",
      status: "SL PROTECTED",
    },
    {
      agent: "Lynx Radar · L2 深扫",
      text: topOpp
        ? `${topOpp.symbol} 实时扫描综合评分 ${topOpp.score.toFixed(1)} · ${topOpp.summary.slice(0, 48)}`
        : liveEthPrice > 0
          ? `ETH/USDT 现价 $${liveEthPrice.toLocaleString()} · 资金费率 ${liveEthFunding >= 0 ? "+" : ""}${liveEthFunding.toFixed(4)}%`
          : "正在扫描 OKX / Bitget / Gate 多交易所永续深度与资金费率...",
      status: "RADAR MATCH",
    },
  ];

  // 轻量 Canvas 粒子与雷达波纹动效（低功耗，respects prefers-reduced-motion）
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || reduced) {
      return undefined;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return undefined;
    }
    const width = 640;
    const height = 360;
    canvas.width = width;
    canvas.height = height;

    const particles = Array.from({ length: 24 }, (_, idx) => ({
      x: (idx * 73) % width,
      y: (idx * 47) % height,
      vx: ((idx % 3) - 1) * 0.25 + 0.15,
      vy: ((idx % 2) - 0.5) * 0.25,
      r: (idx % 3) + 1.2,
    }));

    let rafId = 0;
    const render = (): void => {
      ctx.clearRect(0, 0, width, height);
      for (const p of particles) {
        p.x = (p.x + p.vx + width) % width;
        p.y = (p.y + p.vy + height) % height;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fillStyle = p.r > 2.5 ? "rgba(124, 58, 237, 0.45)" : "rgba(0, 229, 255, 0.4)";
        ctx.fill();
      }
      rafId = window.requestAnimationFrame(render);
    };
    rafId = window.requestAnimationFrame(render);
    return () => {
      window.cancelAnimationFrame(rafId);
    };
  }, [reduced]);

  // 仅用于轮播展示实时行情与风控决策气泡（不使用任何随机伪造数值）
  useEffect(() => {
    if (reduced) {
      return undefined;
    }
    const id = window.setInterval(() => {
      setBubbleIndex((prev) => (prev + 1) % 3);
    }, 3500);
    return () => {
      window.clearInterval(id);
    };
  }, [reduced]);

  const activeBubble = decisionBubbles[bubbleIndex] ?? {
    agent: "Lynx Council · CDO",
    text: "BTC/USDT 顺势信号确认 (置信度 0.81) → 送审 Lynx Shield",
    status: "SHIELD ALLOW",
  };

  return (
    <section className="relative overflow-hidden pb-16 pt-10 sm:pb-24 sm:pt-16">
      {/* 粒子画布 + 猞猁眼睛雷达扫描光圈背景 */}
      <canvas
        ref={canvasRef}
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 h-full w-full opacity-45"
      />
      <div
        aria-hidden="true"
        className="pointer-events-none absolute left-1/2 top-10 h-[340px] w-[340px] max-w-[92vw] -translate-x-1/2 rounded-full border border-[#00E5FF]/15 sm:h-[560px] sm:w-[560px]"
      >
        <div className="absolute inset-8 rounded-full border border-[#7C3AED]/20" />
        <div className="absolute inset-20 rounded-full border border-[#00E5FF]/20" />
        <div
          className={cnSweep(Boolean(reduced))}
          style={{
            background:
              "conic-gradient(from 0deg, rgba(0, 229, 255, 0.16), transparent 65deg, transparent 360deg)",
          }}
        />
      </div>

      <div className="relative mx-auto grid max-w-7xl items-center gap-10 px-4 sm:px-6 lg:grid-cols-12 lg:px-8">
        <motion.div
          initial={reduced ? false : { opacity: 0, y: 14 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.45 }}
          className="lg:col-span-6"
        >
          <div className="inline-flex items-center gap-2 rounded-full border border-[#00E5FF]/35 bg-[#00E5FF]/10 px-3.5 py-1 text-xs font-medium text-[#00E5FF]">
            <Lock className="h-3.5 w-3.5" />
            <span>{copy.heroBadge}</span>
          </div>

          <h1 className="mt-5 text-4xl font-black tracking-tight sm:text-5xl lg:text-6xl">
            <span className="bg-gradient-to-r from-[#00E5FF] via-cyan-200 to-[#7C3AED] bg-clip-text text-transparent">
              {copy.heroTitle}
            </span>
          </h1>
          <p className="mt-2 text-xs font-semibold uppercase tracking-[0.22em] text-[var(--lynx-text-muted)]">
            See the Alpha. Trade with Discipline.
          </p>

          <p className="mt-5 max-w-xl text-base leading-relaxed text-[var(--lynx-text-muted)] sm:text-lg">
            {copy.heroSubtitle}
          </p>

          <div className="mt-8 flex flex-wrap items-center gap-3.5">
            <Link
              href="/register"
              className="inline-flex items-center gap-2 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-6 py-3.5 text-sm font-bold text-[#0A0B0F] shadow-xl shadow-[#00E5FF]/25 transition-transform hover:-translate-y-0.5"
            >
              <span>{copy.heroPrimaryCta}</span>
              <ArrowRight className="h-4 w-4" />
            </Link>
            <Link
              href="/design"
              className="lynx-glass inline-flex items-center gap-2 rounded-xl px-5 py-3.5 text-sm font-medium text-[var(--lynx-text)] transition-colors hover:border-[#00E5FF]/60"
            >
              <Cpu className="h-4 w-4 text-[#00E5FF]" />
              <span>{copy.heroSecondaryCta}</span>
            </Link>
          </div>

          <div className="mt-8 flex flex-wrap items-center gap-5 text-xs text-[var(--lynx-text-muted)]">
            <span className="inline-flex items-center gap-1.5">
              <Radar className="h-3.5 w-3.5 text-[#00E5FF]" /> 5,000+ 交易对实时雷达
            </span>
            <span className="inline-flex items-center gap-1.5">
              <Bot className="h-3.5 w-3.5 text-[#7C3AED]" /> DeepSeek 多专家委员会
            </span>
            <span className="inline-flex items-center gap-1.5">
              <ShieldCheck className="h-3.5 w-3.5 text-[#16C784]" /> Lynx Shield 风控一票否决
            </span>
          </div>
        </motion.div>

        {/* 右侧：实时跳动模拟仪表盘（明确标注"演示数据"） */}
        <motion.div
          initial={reduced ? false : { opacity: 0, scale: 0.98 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.5, delay: 0.08 }}
          className="lg:col-span-6"
        >
          <div
            data-testid="hero-demo-dashboard"
            className="lynx-glass relative overflow-hidden rounded-2xl border border-[#00E5FF]/25 p-5 shadow-2xl shadow-black/50"
          >
            <div className="mb-4 flex flex-wrap items-center justify-between gap-2 border-b border-[var(--lynx-glass-border)] pb-3">
              <div className="flex items-center gap-2">
                <SimulationBadge environment="demo" />
                <span className="rounded-md bg-white/10 px-2 py-0.5 text-[11px] font-semibold text-amber-300">
                  {copy.demoDataBadge}
                </span>
              </div>
              <span className="lynx-mono-num inline-flex items-center gap-1.5 text-[11px] text-[#16C784]">
                <span className="h-2 w-2 rounded-full bg-[#16C784]" />
                WS · 92ms
              </span>
            </div>

            {/* 实时行情参考与雷达快照 */}
            <div className="grid gap-4 sm:grid-cols-2">
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3.5">
                <div className="text-[11px] text-[var(--lynx-text-muted)]">BTC 永续实时指数 (USDT)</div>
                <div className="mt-1 text-2xl font-bold text-[var(--lynx-text)]">
                  {liveBtcPrice > 0 ? <TickerNumber value={liveBtcPrice} prefix="$" decimals={1} /> : "--"}
                </div>
                <div className="mt-1 text-xs">
                  24h 涨跌：<PnLText value={liveBtcChg} suffix="%" />
                </div>
              </div>

              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3.5">
                <div className="mb-1 flex items-center justify-between text-[11px] text-[var(--lynx-text-muted)]">
                  <span>风控策略框架</span>
                  <span className="text-[#16C784]">多所实时驱动</span>
                </div>
                <svg viewBox="0 0 340 100" className="h-14 w-full overflow-visible">
                  <defs>
                    <linearGradient id="heroCurveGrad" x1="0" y1="0" x2="1" y2="0">
                      <stop offset="0%" stopColor="#00E5FF" />
                      <stop offset="100%" stopColor="#16C784" />
                    </linearGradient>
                  </defs>
                  <path
                    d={DEMO_PATH_POINTS}
                    fill="none"
                    stroke="url(#heroCurveGrad)"
                    strokeWidth="2.5"
                    strokeLinecap="round"
                  />
                </svg>
              </div>
            </div>

            {/* 实时币种卡片 */}
            <div className="mt-3.5 grid gap-2.5 sm:grid-cols-2">
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold">BTC/USDT:USDT</span>
                  <Badge variant="profit">实时行情</Badge>
                </div>
                <div className="mt-1.5 flex items-center justify-between text-[var(--lynx-text-muted)]">
                  <span>OKX 永续指数</span>
                  {liveBtcPrice > 0 ? <PriceText value={liveBtcPrice} decimals={1} /> : <span>同步中...</span>}
                </div>
              </div>
              <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/25 p-3 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-semibold">ETH/USDT:USDT</span>
                  <Badge variant="cyan">费率监控</Badge>
                </div>
                <div className="mt-1.5 flex items-center justify-between text-[var(--lynx-text-muted)]">
                  <span>{liveEthPrice > 0 ? `$${liveEthPrice.toLocaleString()}` : "同步中..."}</span>
                  <PnLText value={liveEthFunding} suffix="%" />
                </div>
              </div>
            </div>

            {/* AI 决策气泡 */}
            <div className="mt-3.5 rounded-xl border border-[#7C3AED]/40 bg-gradient-to-r from-[#00E5FF]/10 to-[#7C3AED]/10 p-3 text-xs">
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[#00E5FF]">{activeBubble.agent}</span>
                <Badge variant="purple">{activeBubble.status}</Badge>
              </div>
              <p className="mt-1 text-slate-300">{activeBubble.text}</p>
            </div>
          </div>
        </motion.div>
      </div>
    </section>
  );
}

function cnSweep(reduced: boolean): string {
  return reduced
    ? "absolute inset-0 rounded-full opacity-35"
    : "absolute inset-0 animate-spin rounded-full opacity-60 [animation-duration:18s]";
}
