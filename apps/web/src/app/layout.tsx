import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/inter/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "@fontsource/jetbrains-mono/600.css";
import "@fontsource/jetbrains-mono/700.css";
import type { Metadata } from "next";
import type { ReactElement, ReactNode } from "react";
import { Providers } from "../components/Providers";
import "./globals.css";

export const metadata: Metadata = {
  metadataBase: new URL(process.env.NEXT_PUBLIC_SITE_URL ?? "https://alphalynx.aigoogle.xyz"),
  title: {
    default: "AlphaLynx · 灵犀 | 洞见先机，纪律执行",
    template: "%s | AlphaLynx · 灵犀",
  },
  description: "See the Alpha. Trade with Discipline. 非托管多租户 AI 量化交易 SaaS 平台",
  icons: {
    icon: "/icon.svg",
    shortcut: "/favicon.ico",
  },
  manifest: "/manifest.webmanifest",
  appleWebApp: {
    capable: true,
    statusBarStyle: "black-translucent",
    title: "AlphaLynx · 灵犀",
  },
};

export default function RootLayout({ children }: { children: ReactNode }): ReactElement {
  return (
    <html lang="zh-CN" className="dark">
      <body className="lynx-canvas min-h-screen antialiased">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
