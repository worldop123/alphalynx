"use client";

import { Badge } from "@alphalynx/ui";
import { KeyRound, LockKeyhole, Network, ShieldCheck, Wallet } from "lucide-react";
import Link from "next/link";
import type { ReactElement } from "react";
import { MARKETING_COPY, SECURITY_PILLARS } from "../../lib/marketing/content";
import { useAppStore } from "../../store/useAppStore";

const SEC_ICONS = {
  "no-withdraw": ShieldCheck,
  envelope: LockKeyhole,
  "non-custodial": Wallet,
  "ip-whitelist": Network,
  "totp-rls": KeyRound,
} as const;

/**
 * 8. 安全专区：API 无提现权限、AES-256-GCM 银行级信封加密、资金留在用户自有交易所账户、IP 白名单与 2FA。
 */
export function SecuritySection(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const copy = MARKETING_COPY[locale];

  return (
    <section id="security" className="mx-auto max-w-7xl px-4 py-16 sm:px-6 lg:px-8">
      <div className="mb-8 flex flex-col justify-between gap-4 sm:flex-row sm:items-end">
        <div>
          <Badge variant="profit">Zero-Custody Architecture</Badge>
          <h2 className="mt-3 text-2xl font-bold tracking-tight sm:text-3xl">
            {copy.securityTitle}
          </h2>
          <p className="mt-1.5 text-sm text-[var(--lynx-text-muted)]">{copy.securitySub}</p>
        </div>
        <Link
          href="/security"
          className="rounded-lg border border-[var(--lynx-glass-border)] px-3.5 py-2 text-xs font-medium hover:border-[#16C784] hover:text-[#16C784]"
        >
          查看完整安全白皮书
        </Link>
      </div>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
        {SECURITY_PILLARS.map((item) => {
          const Icon = SEC_ICONS[item.id as keyof typeof SEC_ICONS];
          return (
            <div
              key={item.id}
              className="lynx-glass flex flex-col justify-between rounded-2xl p-5"
            >
              <div>
                <div className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-xl border border-[#16C784]/40 bg-[#16C784]/10 text-[#16C784]">
                  <Icon className="h-5 w-5" />
                </div>
                <h3 className="text-base font-bold">{item.title}</h3>
                <p className="mt-2 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                  {item.desc}
                </p>
              </div>
              <div className="lynx-mono-num mt-4 rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-1.5 text-[11px] text-[#16C784]">
                {item.spec}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}
