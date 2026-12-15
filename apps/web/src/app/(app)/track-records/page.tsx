"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  EmptyState,
  Skeleton,
  asStr,
  useLynxToast,
} from "@alphalynx/ui";
import { Copy, ExternalLink, ShieldCheck } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState, type ReactElement } from "react";
import { MESSAGES } from "../../../i18n/messages";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function VerifiableTrackRecordsPage(): ReactElement {
  const { apiClient } = useConsoleRealtime();
  const locale = useAppStore((s) => s.locale);
  const accessToken = useAppStore((s) => s.accessToken);
  const { toast } = useLynxToast();
  const msg = MESSAGES[locale];

  const [loading, setLoading] = useState(true);
  const [bots, setBots] = useState<Array<{ id: string; name: string; environment: string; strategy_code: string }>>([]);
  const [selectedBotId, setSelectedBotId] = useState("");
  const [hideAmounts, setHideAmounts] = useState(true);
  const [issuedRecord, setIssuedRecord] = useState<Record<string, unknown> | null>(null);
  const [issuing, setIssuing] = useState(false);

  const loadBots = useCallback(async () => {
    setLoading(true);
    try {
      if (!accessToken) {
        return;
      }
      const res = await apiClient.listBots();
      const items = Array.isArray(res.data) ? res.data : [];
      setBots(
        items.map((b) => ({
          id: b.id,
          name: b.name,
          environment: b.environment,
          strategy_code: b.strategy_code,
        }))
      );
      if (items[0]) {
        setSelectedBotId(items[0].id);
      }
    } catch (err) {
      toast({
        variant: "error",
        title: "加载机器人列表失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setLoading(false);
    }
  }, [apiClient, accessToken, toast]);

  useEffect(() => {
    void loadBots();
  }, [loadBots]);

  const handleIssue = async (): Promise<void> => {
    if (!selectedBotId) {
      toast({ variant: "error", title: "请先选择一个运行过的机器人" });
      return;
    }
    setIssuing(true);
    try {
      const res = await apiClient.issueVerifiableTrackRecord({
        bot_id: selectedBotId,
        hide_absolute_amounts: hideAmounts,
      });
      setIssuedRecord(res.data);
      toast({ variant: "success", title: "HMAC-SHA256 防篡改业绩凭证签发成功" });
    } catch (err) {
      toast({
        variant: "error",
        title: "签发业绩凭证失败",
        description: err instanceof Error ? err.message : "请重试",
      });
    } finally {
      setIssuing(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold tracking-tight">{msg.trackRecordTitle}</h1>
        <p className="text-xs text-[var(--lynx-text-muted)]">
          业绩全部由平台真实私密成交与净值快照直接计算签名（禁止手工填写），支持隐私脱敏隐藏绝对金额并生成可公开核验链接。
        </p>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-sm">
            <ShieldCheck className="h-4 w-4 text-[#16C784]" />
            签发防篡改分享凭证
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4 text-xs">
          {loading ? (
            <Skeleton className="h-24 w-full" />
          ) : bots.length === 0 ? (
            <EmptyState
              title="暂无可用机器人记录"
              description="请先在模拟盘或实盘运行一个机器人，即可基于系统流水生成防篡改业绩见证链接"
            />
          ) : (
            <div className="flex flex-wrap items-center gap-3">
              <select
                value={selectedBotId}
                onChange={(e) => {
                  setSelectedBotId(e.target.value);
                }}
                className="min-w-[260px] rounded-lg border border-white/10 bg-black/30 px-3 py-2"
              >
                {bots.map((b) => (
                  <option key={b.id} value={b.id}>
                    {b.name} [{b.strategy_code}] ({b.environment === "live" ? "实盘 LIVE" : "模拟"})
                  </option>
                ))}
              </select>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={hideAmounts}
                  onChange={(e) => {
                    setHideAmounts(e.target.checked);
                  }}
                />
                <span>隐私脱敏：隐藏本金与绝对盈亏金额（仅公开收益率/夏普/回撤比率）</span>
              </label>
              <Button variant="primary" size="sm" disabled={issuing} onClick={() => void handleIssue()}>
                {issuing ? "签名生成中..." : "生成 HMAC 防篡改凭证"}
              </Button>
            </div>
          )}

          {issuedRecord ? (
            <div className="rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/5 p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Badge variant={issuedRecord.is_simulated ? "warning" : "profit"}>
                    {asStr(issuedRecord.env_badge)}
                  </Badge>
                  <span className="lynx-mono-num text-[11px]">凭证编号: {asStr(issuedRecord.record_id)}</span>
                </div>
                <Link
                  href={`/verify/track-record/${encodeURIComponent(asStr(issuedRecord.share_token))}`}
                  className="inline-flex items-center gap-1 font-semibold text-[#00E5FF] hover:underline"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                  打开免登录公开核验页
                </Link>
              </div>

              <div className="grid gap-3 sm:grid-cols-4">
                <div>
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">核验收益率 ROI</div>
                  <div className="lynx-mono-num text-base font-bold text-[#16C784]">
                    {asStr(issuedRecord.roi_pct)}%
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">夏普比率</div>
                  <div className="lynx-mono-num text-base font-bold">{asStr(issuedRecord.sharpe_ratio)}</div>
                </div>
                <div>
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">最大回撤</div>
                  <div className="lynx-mono-num text-base font-bold text-amber-300">
                    -{asStr(issuedRecord.max_drawdown_pct)}%
                  </div>
                </div>
                <div>
                  <div className="text-[10px] text-[var(--lynx-text-muted)]">绝对金额</div>
                  <div className="lynx-mono-num text-base font-bold">
                    {issuedRecord.amounts_masked ? "*** (已隐私脱敏)" : `${asStr(issuedRecord.net_pnl_usdt)} USDT`}
                  </div>
                </div>
              </div>

              <div className="flex items-center justify-between rounded-lg border border-white/10 bg-black/40 px-3 py-2 lynx-mono-num text-[11px]">
                <span className="truncate">HMAC-SHA256: {asStr(issuedRecord.hmac_signature)}</span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    void navigator.clipboard.writeText(JSON.stringify(issuedRecord, null, 2));
                    toast({ variant: "success", title: "完整签名载荷 JSON 已复制" });
                  }}
                >
                  <Copy className="mr-1 h-3 w-3" />
                  复制签名载荷
                </Button>
              </div>
            </div>
          ) : null}
        </CardContent>
      </Card>
    </div>
  );
}
