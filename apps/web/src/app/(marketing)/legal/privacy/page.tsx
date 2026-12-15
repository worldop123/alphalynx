import { Badge } from "@alphalynx/ui";
import type { Metadata } from "next";
import type { ReactElement } from "react";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "隐私保护政策",
  description: "AlphaLynx · 灵犀 用户隐私数据、API 凭证加密保护与多租户隔离政策。",
};

export default function LegalPrivacyPage(): ReactElement {
  return (
    <article className="mx-auto max-w-3xl space-y-5 px-4 py-14 sm:px-6 lg:px-8">
      <Badge variant="default">Privacy Policy · v2026.1</Badge>
      <h1 className="text-3xl font-black tracking-tight">隐私保护政策</h1>
      <p className="text-xs text-[var(--lynx-text-muted)]">生效版本：v2026.1（更新日期：2026-12-01）</p>

      <section className="lynx-glass space-y-3 rounded-2xl p-6 text-xs leading-6 text-slate-300">
        <h2 className="text-sm font-bold text-[#00E5FF]">1. 数据最小化收集</h2>
        <p>
          我们仅收集账户注册与风控审计所必需的邮箱、加密密码摘要（Argon2）、登录设备与安全审计日志，以及经 AES-256-GCM 信封加密保护的交易所受限 API 凭证。
        </p>

        <h2 className="pt-2 text-sm font-bold text-[#00E5FF]">2. 密钥绝不脱敏外泄</h2>
        <p>
          系统日志、异常堆栈及前端响应中永不输出 API Secret 或 Passphrase 明文；数据库表均启用 PostgreSQL 行级安全策略（RLS）保障多租户隔离。
        </p>

        <h2 className="pt-2 text-sm font-bold text-[#00E5FF]">3. 您的权利</h2>
        <p>
          您可随时在设置中心解绑并销毁任意交易所 API 凭证、撤销历史登录设备授权或申请注销账户。
        </p>
      </section>
    </article>
  );
}
