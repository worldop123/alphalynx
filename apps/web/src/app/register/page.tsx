"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactElement, type SyntheticEvent } from "react";
import { createBrowserApiClient } from "../../lib/realtime/centrifugeClient";

export default function RegisterPage(): ReactElement {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [inviteCode, setInviteCode] = useState("");
  const [terms, setTerms] = useState(false);
  const [privacy, setPrivacy] = useState(false);
  const [risk, setRisk] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const handleSendCode = async (): Promise<void> => {
    setError(null);
    setMsg(null);
    try {
      const api = createBrowserApiClient(() => null);
      await api.sendEmailCode(email, "register");
      setMsg("验证码已发送（本地开发可在服务端日志或测试发送器查看）。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "发送验证码失败");
    }
  };

  const handleRegister = async (e: SyntheticEvent<HTMLFormElement>): Promise<void> => {
    e.preventDefault();
    setError(null);
    if (!terms || !privacy || !risk) {
      setError("请先阅读并勾选用户协议、隐私政策与风险告知书。");
      return;
    }
    try {
      const api = createBrowserApiClient(() => null);
      await api.register({
        email,
        display_name: displayName,
        password,
        verification_code: code,
        invite_code: inviteCode.trim() || null,
        terms_accepted: terms,
        terms_version: "2026.1",
        privacy_accepted: privacy,
        privacy_version: "2026.1",
        risk_disclosure_accepted: risk,
        risk_disclosure_version: "2026.1",
      });
      router.push("/login");
    } catch (err) {
      setError(err instanceof Error ? err.message : "注册失败");
    }
  };

  return (
    <main className="flex min-h-screen items-center justify-center bg-[var(--lynx-bg)] px-4 py-10 text-[var(--lynx-text)]">
      <div className="lynx-glass w-full max-w-md rounded-2xl p-6">
        <h1 className="text-2xl font-bold text-[var(--lynx-text)]">注册 AlphaLynx · 灵犀</h1>
        <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">免费赠送 10,000 模拟 U（影子盘）立刻上手体验</p>
        {msg ? (
          <div className="mt-3 rounded-lg border border-[#16C784]/40 bg-[#16C784]/10 px-3 py-2 text-xs text-[#16C784]">
            {msg}
          </div>
        ) : null}
        {error ? (
          <div className="mt-3 rounded-lg border border-[#EA3943]/40 bg-[#EA3943]/10 px-3 py-2 text-xs text-[#EA3943]">
            {error}
          </div>
        ) : null}

        <form
          onSubmit={(e) => {
            void handleRegister(e);
          }}
          className="mt-4 space-y-3"
        >
          <input
            type="email"
            required
            placeholder="邮箱"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
            }}
            className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)]"
          />
          <div className="flex gap-2">
            <input
              type="text"
              required
              placeholder="邮箱验证码"
              value={code}
              onChange={(e) => {
                setCode(e.target.value);
              }}
              className="min-h-[44px] flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)]"
            />
            <button
              type="button"
              onClick={() => {
                void handleSendCode();
              }}
              className="min-h-[44px] shrink-0 rounded-lg border border-[#00E5FF]/50 px-3 text-xs font-semibold text-[#00E5FF]"
            >
              发送验证码
            </button>
          </div>
          <input
            type="text"
            required
            placeholder="昵称"
            value={displayName}
            onChange={(e) => {
              setDisplayName(e.target.value);
            }}
            className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)]"
          />
          <input
            type="password"
            required
            minLength={8}
            placeholder="密码（至少 8 位）"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
            }}
            className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)]"
          />
          <input
            type="text"
            placeholder="邀请码（选填）"
            value={inviteCode}
            onChange={(e) => {
              setInviteCode(e.target.value);
            }}
            className="min-h-[44px] w-full rounded-lg border border-[var(--lynx-glass-border)] bg-[var(--lynx-surface)] px-3 py-2 text-sm text-[var(--lynx-text)]"
          />

          <div className="space-y-2 pt-1 text-xs text-[var(--lynx-text)]">
            <label className="flex min-h-[36px] items-center gap-2">
              <input
                type="checkbox"
                checked={terms}
                onChange={(e) => {
                  setTerms(e.target.checked);
                }}
              />
              <span>我已阅读并同意《用户协议》(v2026.1)</span>
            </label>
            <label className="flex min-h-[36px] items-center gap-2">
              <input
                type="checkbox"
                checked={privacy}
                onChange={(e) => {
                  setPrivacy(e.target.checked);
                }}
              />
              <span>我已阅读并同意《隐私政策》(v2026.1)</span>
            </label>
            <label className="flex min-h-[36px] items-center gap-2">
              <input
                type="checkbox"
                checked={risk}
                onChange={(e) => {
                  setRisk(e.target.checked);
                }}
              />
              <span>我已理解《量化与数字资产交易高风险告知书》(v2026.1)</span>
            </label>
          </div>

          <button
            type="submit"
            className="min-h-[44px] w-full rounded-lg bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] py-2.5 text-sm font-bold text-[#0A0B0F]"
          >
            完成注册
          </button>
        </form>

        <div className="mt-4 text-center text-xs text-[var(--lynx-text-muted)]">
          <Link href="/login" className="hover:text-[#00E5FF]">
            已有账号？返回登录
          </Link>
        </div>
      </div>
    </main>
  );
}
