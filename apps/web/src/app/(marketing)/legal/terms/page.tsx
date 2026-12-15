import { Badge } from "@alphalynx/ui";
import type { Metadata } from "next";
import type { ReactElement } from "react";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "用户服务协议",
  description: "AlphaLynx · 灵犀 平台用户服务协议与合规使用规范（版本 v2026.1）。",
};

export default function LegalTermsPage(): ReactElement {
  return (
    <article className="mx-auto max-w-3xl space-y-5 px-4 py-14 sm:px-6 lg:px-8">
      <Badge variant="default">Legal · v2026.1</Badge>
      <h1 className="text-3xl font-black tracking-tight">AlphaLynx · 灵犀 用户服务协议</h1>
      <p className="text-xs text-[var(--lynx-text-muted)]">生效版本：v2026.1（更新日期：2026-12-01）</p>

      <section className="lynx-glass space-y-3 rounded-2xl p-6 text-xs leading-6 text-slate-300">
        <h2 className="text-sm font-bold text-[#00E5FF]">1. 非托管服务性质</h2>
        <p>
          AlphaLynx · 灵犀（以下简称“本平台”）仅提供量化策略研发、回测分析、AI 辅助研判、风控纪律校验与交易所 API 自动化执行技术服务。本平台不托管、不归集、不触碰用户的任何法币或数字资产。
        </p>

        <h2 className="pt-2 text-sm font-bold text-[#00E5FF]">2. API 权限与合规限制</h2>
        <p>
          用户绑定至本平台的第三方交易所 API Key 仅限读取与交易权限，严禁开启提现或内部出金划转权限；一旦检测到提现权限，系统将自动拒绝绑定。用户严禁利用本平台实施任何形式的自成交、对敲、刷量或操纵市场行为。
        </p>

        <h2 className="pt-2 text-sm font-bold text-[#00E5FF]">3. 风险承担与免责</h2>
        <p>
          数字资产及衍生品交易具有显著波动性与本金亏损风险。本平台展示的历史回测数据、模拟盘表现及 AI 分析结论均不代表未来收益或投资建议，用户须自行承担全部交易盈亏结果。
        </p>
      </section>
    </article>
  );
}
