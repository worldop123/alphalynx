import { Badge } from "@alphalynx/ui";
import type { Metadata } from "next";
import type { ReactElement } from "react";
import { SecuritySection } from "../../../components/marketing/SecuritySection";
import { TradingModesTable } from "../../../components/marketing/TradingModesTable";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "安全架构与非托管声明",
  description:
    "AlphaLynx 不托管任何用户资金：API 严格拒绝提现权限、AES-256-GCM 信封加密、固定出口 IP 白名单、TOTP 2FA 与 PostgreSQL RLS 隔离。",
};

export default function SecurityPage(): ReactElement {
  return (
    <div className="pt-8">
      <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
        <Badge variant="profit">Security Architecture</Badge>
        <h1 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">
          银行级凭证防护与硬编码风控底线
        </h1>
        <p className="mt-3 max-w-2xl text-sm leading-relaxed text-[var(--lynx-text-muted)]">
          从浏览器 TLS 传输、API 网关防刷限流、Vault/KMS 信封密钥管理，到 PostgreSQL 行级策略与防自成交合规校对，安全机制贯穿数据流与执行流每一层。
        </p>
      </div>
      <SecuritySection />
      <TradingModesTable />
    </div>
  );
}
