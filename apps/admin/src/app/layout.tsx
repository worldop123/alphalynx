import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/inter/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "@fontsource/jetbrains-mono/600.css";
import "@fontsource/jetbrains-mono/700.css";
import type { Metadata } from "next";
import type { ReactElement, ReactNode } from "react";
import { AdminShell } from "../components/AdminShell";
import { AdminProviders } from "../components/Providers";
import "./globals.css";

export const metadata: Metadata = {
  title: "AlphaLynx · 灵犀 管理后台",
  description: "AlphaLynx Admin Console",
  icons: {
    icon: "/icon.svg",
    shortcut: "/favicon.ico",
  },
};

export default function AdminLayout({ children }: { children: ReactNode }): ReactElement {
  return (
    <html lang="zh-CN" className="dark">
      <body className="lynx-canvas min-h-screen antialiased">
        <AdminProviders>
          <AdminShell>{children}</AdminShell>
        </AdminProviders>
      </body>
    </html>
  );
}
