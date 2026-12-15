"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactElement, type SyntheticEvent } from "react";
import { createBrowserApiClient } from "../../lib/realtime/centrifugeClient";
import { useAppStore } from "../../store/useAppStore";

export default function LoginPage(): ReactElement {
  const router = useRouter();
  const setSession = useAppStore((s) => s.setSession);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totpCode, setTotpCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const handleLogin = async (e: SyntheticEvent<HTMLFormElement>): Promise<void> => {
    e.preventDefault();
    if (loading) {
      return;
    }
    setError(null);
    setLoading(true);
    try {
      const api = createBrowserApiClient(() => null);
      const res = await api.login({
        email,
        password,
        totp_code: totpCode.trim() || null,
      });
      const tok = res.data.access_token;
      if (typeof window !== "undefined" && res.data.refresh_token) {
        window.localStorage.setItem("alphalynx_refresh_token", res.data.refresh_token);
      }
      const authedApi = createBrowserApiClient(() => tok);
      let resolvedUserId: string | undefined;
      let resolvedRoles: string[] | undefined;
      try {
        const me = await authedApi.getMe();
        resolvedUserId = typeof me.data.id === "string" ? me.data.id : undefined;
        resolvedRoles = Array.isArray((me.data as { roles?: unknown }).roles)
          ? ((me.data as { roles?: string[] }).roles ?? [])
          : undefined;
      } catch {
        resolvedUserId = undefined;
      }
      setSession(tok, email, resolvedUserId, resolvedRoles);
      router.push("/dashboard");
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--lynx-bg)] px-4 py-8 text-[var(--lynx-text)]">
      <div className="lynx-glass w-full max-w-md rounded-2xl p-6">
        <h1 className="text-2xl font-bold text-[var(--lynx-text)]">登录 AlphaLynx · 灵犀</h1>
        <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">安全认证登录 · 进入后即可用 10,000 模拟 U 一键体验</p>

        {error ? (
          <div className="mt-4 rounded-lg border border-[#EA3943]/40 bg-[#EA3943]/10 px-3 py-2 text-xs text-[#EA3943]">
            {error}
          </div>
        ) : null}

        <form
          onSubmit={(e) => {
            void handleLogin(e);
          }}
          className="mt-5 space-y-4"
        >
          <div>
            <label className="block text-xs text-[var(--lynx-text-muted)]">邮箱</label>
            <input
              type="email"
              required
              value={email}
              onChange={(e) => {
                setEmail(e.target.value);
              }}
              className="mt-1 min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)] outline-none focus:border-[#00E5FF]"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--lynx-text-muted)]">密码</label>
            <input
              type="password"
              required
              value={password}
              onChange={(e) => {
                setPassword(e.target.value);
              }}
              className="mt-1 min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)] outline-none focus:border-[#00E5FF]"
            />
          </div>
          <div>
            <label className="block text-xs text-[var(--lynx-text-muted)]">
              两步验证码（未开启可留空）
            </label>
            <input
              type="text"
              inputMode="numeric"
              value={totpCode}
              onChange={(e) => {
                setTotpCode(e.target.value);
              }}
              placeholder="6 位动态口令（可选）"
              className="mt-1 min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)] outline-none focus:border-[#00E5FF]"
            />
          </div>
          <button
            type="submit"
            disabled={loading}
            className="min-h-[44px] w-full rounded-lg bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] py-2.5 text-sm font-bold text-[#0A0B0F] disabled:opacity-50"
          >
            {loading ? "登录中..." : "立即登录"}
          </button>
        </form>

        <div className="mt-4 flex flex-wrap justify-between gap-2 text-xs text-[var(--lynx-text-muted)]">
          <Link href="/register" className="hover:text-[#00E5FF]">
            没有账号？免费注册
          </Link>
          <Link href="/dashboard" className="hover:text-[#00E5FF]">
            先逛逛控制台 →
          </Link>
        </div>
      </div>
    </main>
  );
}
