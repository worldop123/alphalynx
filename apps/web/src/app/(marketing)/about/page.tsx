import { Badge } from "@alphalynx/ui";
import { Bot, Cpu, Radar, ShieldCheck } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactElement } from "react";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "关于我们",
  description: "了解 AlphaLynx · 灵犀的产品理念：洞见先机，纪律执行，用工程确定性守护交易规则。",
};

export default function AboutPage(): ReactElement {
  return (
    <div className="mx-auto max-w-5xl px-4 py-14 sm:px-6 lg:px-8">
      <Badge variant="cyan">About AlphaLynx · 灵犀</Badge>
      <h1 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">
        洞见先机，纪律执行
      </h1>
      <p className="mt-4 text-sm leading-7 text-slate-300">
        AlphaLynx · 灵犀 是一支由量化系统架构师、低延迟基础设施工程师与风控研究员打造的多租户 AI 量化交易 SaaS 平台。我们坚信：量化工具的核心使命不是替代用户承担无限风险，而是用透明的数据、严格的回测与不可绕过的风控纪律，帮助交易者把每一套策略稳定执行到位。
      </p>

      <div className="mt-10 grid gap-4 sm:grid-cols-2">
        <div className="lynx-glass rounded-2xl p-5">
          <Radar className="h-5 w-5 text-[#00E5FF]" />
          <h2 className="mt-3 text-base font-bold">全实时零轮询底座</h2>
          <p className="mt-1.5 text-xs leading-6 text-[var(--lynx-text-muted)]">
            基于交易所原生 WebSocket + Redis Streams + Centrifugo 构建事件推送通道，所有盘口、成交、持仓与异常状态实时同步，拒绝过时页面数据。
          </p>
        </div>
        <div className="lynx-glass rounded-2xl p-5">
          <ShieldCheck className="h-5 w-5 text-[#16C784]" />
          <h2 className="mt-3 text-base font-bold">非托管与风控优先</h2>
          <p className="mt-1.5 text-xs leading-6 text-[var(--lynx-text-muted)]">
            平台拒绝任何带提现权限的 API Key，禁止实现任何自成交或市场操纵功能，全部计算严格采用 Decimal 定点数。
          </p>
        </div>
        <div className="lynx-glass rounded-2xl p-5">
          <Bot className="h-5 w-5 text-[#7C3AED]" />
          <h2 className="mt-3 text-base font-bold">可审计的 AI 协同</h2>
          <p className="mt-1.5 text-xs leading-6 text-[var(--lynx-text-muted)]">
            DeepSeek 多专家委员会记录每一次输入摘要、专家研判与风控拦截结果，让模型决策有据可查、可量化评估。
          </p>
        </div>
        <div className="lynx-glass rounded-2xl p-5">
          <Cpu className="h-5 w-5 text-[#00E5FF]" />
          <h2 className="mt-3 text-base font-bold">欢迎机构与团队合作</h2>
          <p className="mt-1.5 text-xs leading-6 text-[var(--lynx-text-muted)]">
            如需 Team 机构协作版私有化部署、多租户子账户定制或策略研发对接，欢迎注册体验或查看开发者文档。
          </p>
        </div>
      </div>

      <div className="mt-10 flex flex-wrap gap-3">
        <Link
          href="/register"
          className="rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-5 py-2.5 text-sm font-bold text-[#0A0B0F]"
        >
          立即免费开始
        </Link>
        <Link
          href="/docs"
          className="lynx-glass rounded-xl px-5 py-2.5 text-sm font-medium hover:border-[#00E5FF]"
        >
          阅读技术文档
        </Link>
      </div>
    </div>
  );
}
