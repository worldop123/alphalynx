"use client";

import { LynxLogo } from "@alphalynx/ui";
import { AlertTriangle, Code2, Globe, Send } from "lucide-react";
import Link from "next/link";
import type { ReactElement } from "react";
import { MARKETING_COPY } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

/**
 * 营销页风险提示醒目区块 + 页脚（产品、资源、法律条款、社交媒体）。
 */
export function MarketingFooter(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];

  return (
    <footer className="mt-20 border-t border-[var(--lynx-glass-border)] bg-black/25">
      <div className="mx-auto max-w-7xl px-4 py-12 sm:px-6 lg:px-8">
        {/* 醒目风险提示区块 */}
        <div
          data-testid="marketing-risk-warning"
          className="mb-12 rounded-2xl border border-amber-500/40 bg-amber-500/10 p-5 sm:p-6"
        >
          <div className="flex items-start gap-3">
            <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-400" />
            <div className="space-y-1.5">
              <h3 className="text-sm font-bold text-amber-300">{copy.riskTitle}</h3>
              <p className="text-xs leading-relaxed text-amber-100/90">{copy.riskBody}</p>
            </div>
          </div>
        </div>

        <div className="grid gap-8 sm:grid-cols-2 lg:grid-cols-4">
          <div className="space-y-3">
            <LynxLogo variant="color" size={34} showSlogan />
            <p className="text-xs leading-relaxed text-[var(--lynx-text-muted)]">
              非托管多租户 AI 量化交易 SaaS 平台。资金始终保留在您自己的交易所账户，全流程风控一票否决。
            </p>
            <div className="flex items-center gap-3 pt-1 text-[var(--lynx-text-muted)]">
              <a
                href="https://github.com/alphalynx-quant"
                target="_blank"
                rel="noreferrer"
                aria-label="GitHub"
                className="rounded-lg border border-[var(--lynx-glass-border)] p-1.5 hover:border-[#00E5FF] hover:text-[#00E5FF]"
              >
                <Code2 className="h-4 w-4" />
              </a>
              <a
                href="https://t.me/alphalynx_official"
                target="_blank"
                rel="noreferrer"
                aria-label="Telegram"
                className="rounded-lg border border-[var(--lynx-glass-border)] p-1.5 hover:border-[#00E5FF] hover:text-[#00E5FF]"
              >
                <Send className="h-4 w-4" />
              </a>
              <Link
                href="/status"
                aria-label="System Status"
                className="rounded-lg border border-[var(--lynx-glass-border)] p-1.5 hover:border-[#00E5FF] hover:text-[#00E5FF]"
              >
                <Globe className="h-4 w-4" />
              </Link>
            </div>
          </div>

          <div>
            <h4 className="mb-3 text-xs font-semibold uppercase tracking-wider text-[var(--lynx-text)]">
              产品模块
            </h4>
            <ul className="space-y-2 text-xs text-[var(--lynx-text-muted)]">
              <li>
                <Link href="/#radar" className="hover:text-[#00E5FF]">
                  Lynx Radar 机会雷达
                </Link>
              </li>
              <li>
                <Link href="/#council" className="hover:text-[#00E5FF]">
                  Lynx Council AI 委员会
                </Link>
              </li>
              <li>
                <Link href="/strategies" className="hover:text-[#00E5FF]">
                  策略矩阵与回测 Lynx Lab
                </Link>
              </li>
              <li>
                <Link href="/security" className="hover:text-[#00E5FF]">
                  Lynx Shield 安全与风控
                </Link>
              </li>
              <li>
                <Link href="/pricing" className="hover:text-[#00E5FF]">
                  订阅定价方案
                </Link>
              </li>
            </ul>
          </div>

          <div>
            <h4 className="mb-3 text-xs font-semibold uppercase tracking-wider text-[var(--lynx-text)]">
              文档与资源
            </h4>
            <ul className="space-y-2 text-xs text-[var(--lynx-text-muted)]">
              <li>
                <Link href="/docs" className="hover:text-[#00E5FF]">
                  MDX 开发与使用文档
                </Link>
              </li>
              <li>
                <Link href="/blog" className="hover:text-[#00E5FF]">
                  量化研究博客
                </Link>
              </li>
              <li>
                <Link href="/about" className="hover:text-[#00E5FF]">
                  关于 AlphaLynx · 灵犀
                </Link>
              </li>
              <li>
                <Link href="/status" className="hover:text-[#00E5FF]">
                  系统实时运行状态
                </Link>
              </li>
              <li>
                <Link href="/design" className="hover:text-[#00E5FF]">
                  设计系统规范 (/design)
                </Link>
              </li>
            </ul>
          </div>

          <div>
            <h4 className="mb-3 text-xs font-semibold uppercase tracking-wider text-[var(--lynx-text)]">
              法律与合规条款
            </h4>
            <ul className="space-y-2 text-xs text-[var(--lynx-text-muted)]">
              <li>
                <Link href="/legal/terms" className="hover:text-[#00E5FF]">
                  用户服务协议
                </Link>
              </li>
              <li>
                <Link href="/legal/privacy" className="hover:text-[#00E5FF]">
                  隐私保护政策
                </Link>
              </li>
              <li>
                <Link href="/legal/risk" className="hover:text-[#00E5FF]">
                  数字资产量化风险告知书
                </Link>
              </li>
            </ul>
          </div>
        </div>

        <div className="mt-10 flex flex-col items-center justify-between gap-3 border-t border-[var(--lynx-glass-border)] pt-6 text-xs text-[var(--lynx-text-muted)] sm:flex-row">
          <span>© {new Date().getFullYear()} AlphaLynx · 灵犀. All rights reserved.</span>
          <span>Non-Custodial Quant SaaS · Built for Discipline</span>
        </div>
      </div>
    </footer>
  );
}
