"use client";

import { Badge, Button, asNum, asStr, useLynxToast } from "@alphalynx/ui";
import { Copy, Gift } from "lucide-react";
import QRCode from "qrcode";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

const INVITE_CODE = "LYNX88ALPHA";

/**
 * 11. 邀请返佣页面：专属邀请链接、矢量二维码海报卡片、邀请记录与佣金明细。
 */
export default function ReferralsPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [inviteCode, setInviteCode] = useState(INVITE_CODE);
  const [totalInvited, setTotalInvited] = useState(0);
  const [paidCount, setPaidCount] = useState(0);
  const [totalCommission, setTotalCommission] = useState("0.00");
  const [commissions, setCommissions] = useState<
    Array<{ user: string; tier: string; time: string; commission: string }>
  >([]);
  const [qrDataUrl, setQrDataUrl] = useState<string>("");

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.getMyInvitation(),
      apiClient.getReferralSummary(),
    ]).then(([invRes, refRes]) => {
      if (invRes.status === "fulfilled" && invRes.value.data.invite_code !== undefined) {
        setInviteCode(asStr(invRes.value.data.invite_code, INVITE_CODE));
      }
      if (refRes.status === "fulfilled") {
        const d = refRes.value.data;
        if (d.invites_count !== undefined) setTotalInvited(asNum(d.invites_count, 0));
        if (d.settled_usdt !== undefined || d.total_earned_usdt !== undefined) {
          setTotalCommission(asStr(d.total_earned_usdt ?? d.settled_usdt, "0"));
        }
        if (Array.isArray(d.records)) {
          setPaidCount(d.records.length);
          setCommissions(
            d.records.map((r: Record<string, unknown>, idx: number) => ({
              user: asStr(r.from_user_id, `ref-${String(idx)}`),
              tier: `L${asStr(r.level, "1")}`,
              time: asStr(r.created_at),
              commission: `+$${asStr(r.amount_usdt, "0")}`,
            }))
          );
        }
      }
    });
  }, [accessToken, apiClient]);

  const siteOrigin =
    typeof window !== "undefined"
      ? window.location.origin
      : (process.env.NEXT_PUBLIC_SITE_URL ?? "https://alphalynx.aigoogle.xyz");
  const inviteUrl = `${siteOrigin}/register?invite=${inviteCode}`;

  useEffect(() => {
    let active = true;
    void QRCode.toDataURL(inviteUrl, {
      width: 220,
      margin: 2,
      errorCorrectionLevel: "M",
      color: { dark: "#0A0B0F", light: "#FFFFFF" },
    })
      .then((url) => {
        if (active) {
          setQrDataUrl(url);
        }
      })
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [inviteUrl]);

  const copyLink = (): void => {
    if (typeof navigator !== "undefined" && "clipboard" in navigator) {
      void navigator.clipboard.writeText(inviteUrl);
    }
    toast({ title: "已复制专属邀请链接", description: inviteUrl, variant: "success" });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight">
          <Gift className="h-6 w-6 text-[#00E5FF]" />
          <span>邀请返佣中心</span>
        </h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          邀请好友使用 AlphaLynx 订阅 Pro/Elite 方案，可享透明多级返佣结算
        </p>
      </div>

      <div className="grid gap-5 lg:grid-cols-12">
        <div className="lynx-glass space-y-4 rounded-2xl p-6 text-xs lg:col-span-7">
          <h2 className="text-sm font-bold">专属邀请码与链接</h2>
          <div className="flex flex-wrap items-center gap-2">
            <input
              readOnly
              value={inviteUrl}
              className="lynx-mono-num flex-1 rounded-lg border border-[var(--lynx-glass-border)] bg-black/30 px-3 py-2"
            />
            <Button variant="primary" size="sm" onClick={copyLink}>
              <Copy className="h-3.5 w-3.5" />
              <span>复制链接</span>
            </Button>
          </div>

          <div className="grid gap-3 pt-2 sm:grid-cols-3">
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">已注册好友</div>
              <div className="lynx-mono-num mt-1 text-xl font-bold text-[#00E5FF]">{totalInvited}</div>
            </div>
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">有效付费订阅</div>
              <div className="lynx-mono-num mt-1 text-xl font-bold text-[#16C784]">{paidCount}</div>
            </div>
            <div className="rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 p-3">
              <div className="text-[10px] text-[var(--lynx-text-muted)]">累计结算返佣</div>
              <div className="lynx-mono-num mt-1 text-xl font-bold text-[#16C784]">${totalCommission}</div>
            </div>
          </div>
        </div>

        {/* 二维码海报卡片 */}
        <div className="lynx-glass flex flex-col items-center justify-center rounded-2xl bg-gradient-to-br from-[#00E5FF]/10 to-[#7C3AED]/10 p-6 text-center lg:col-span-5">
          <Badge variant="cyan">专属二维码邀请海报</Badge>
          <div className="my-4 flex h-[176px] w-[176px] items-center justify-center rounded-xl bg-white p-2 text-[#0A0B0F]">
            {qrDataUrl ? (
              <img
                src={qrDataUrl}
                alt={`AlphaLynx 邀请二维码 ${inviteCode}`}
                width={160}
                height={160}
                className="h-40 w-40 rounded"
              />
            ) : (
              <span className="text-[11px] text-slate-500">生成二维码中...</span>
            )}
          </div>
          <div className="text-xs font-bold">AlphaLynx · 灵犀 | 洞见先机，纪律执行</div>
          <div className="lynx-mono-num mt-1 text-[11px] text-[#00E5FF]">邀请码：{inviteCode}</div>
          <a
            href={qrDataUrl || "#"}
            download={`alphalynx-invite-${inviteCode}.png`}
            className="mt-2 text-[11px] text-[#00E5FF] hover:underline"
          >
            保存二维码图片
          </a>
        </div>
      </div>

      <div className="lynx-glass rounded-2xl p-5 text-xs">
        <h2 className="mb-3 font-bold">邀请记录与佣金明细</h2>
        <div className="space-y-2">
          {commissions.map((row) => (
            <div
              key={row.user}
              className="flex flex-wrap items-center justify-between rounded-xl border border-[var(--lynx-glass-border)] bg-black/20 px-4 py-2.5"
            >
              <span className="lynx-mono-num font-semibold">{row.user}</span>
              <Badge variant="purple">{row.tier}</Badge>
              <span className="text-[var(--lynx-text-muted)]">{row.time}</span>
              <span className="lynx-mono-num font-bold text-[#16C784]">{row.commission}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
