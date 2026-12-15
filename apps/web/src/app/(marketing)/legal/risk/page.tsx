import { Badge } from "@alphalynx/ui";
import { AlertTriangle } from "lucide-react";
import type { Metadata } from "next";
import type { ReactElement } from "react";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "数字资产量化风险告知书",
  description: "AlphaLynx · 灵犀 量化交易与衍生品杠杆风险告知书（版本 v2026.1）。",
};

export default function LegalRiskPage(): ReactElement {
  return (
    <article className="mx-auto max-w-3xl space-y-5 px-4 py-14 sm:px-6 lg:px-8">
      <Badge variant="warning">Risk Disclosure · v2026.1</Badge>
      <h1 className="text-3xl font-black tracking-tight">数字资产量化风险告知书</h1>

      <div className="rounded-2xl border border-amber-500/40 bg-amber-500/10 p-5 text-xs leading-6 text-amber-100">
        <div className="mb-2 flex items-center gap-2 font-bold text-amber-300">
          <AlertTriangle className="h-4 w-4" />
          <span>请在开启任何模拟盘或实盘策略前完整阅读以下条款</span>
        </div>
        <p>
          数字资产现货、U 本位永续、币本位合约、交割合约与期权交易存在极高的市场价格波动风险与强平风险。杠杆倍数越高，账户净值回撤乃至爆仓的可能性越大。
        </p>
      </div>

      <section className="lynx-glass space-y-3 rounded-2xl p-6 text-xs leading-6 text-slate-300">
        <h2 className="text-sm font-bold text-[#00E5FF]">1. 历史回测与 AI 模型局限性</h2>
        <p>
          历史回测不代表未来收益。回测环境与真实盘口深度、滑点、网络延迟及流动性枯竭存在差异；DeepSeek 等大模型亦存在推理误差与延迟风险，因此任何 AI 建议均受 Lynx Shield 硬编码风控限制且不构成收益承诺。
        </p>

        <h2 className="pt-2 text-sm font-bold text-[#00E5FF]">2. 熔断机制与极限模式特别告知</h2>
        <p>
          日亏损熔断与总回撤熔断在全部模式下强制生效。极限模式（20x）仅限账户权益不超过 200 USDT 且用户单独签署风险确认后方可启用，极端插针行情中仍可能发生穿仓或瞬时滑点损失。
        </p>

        <h2 className="pt-2 text-sm font-bold text-[#00E5FF]">3. 第三方交易所不可抗力</h2>
        <p>
          若第三方交易所发生维护停机、API 限流变更、撮合异常或行情中断，本平台虽内置重连、对账与异常保护机制，但无法消除交易所端基础设施中断带来的潜在损失。
        </p>
      </section>
    </article>
  );
}
