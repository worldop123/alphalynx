"use client";

import { AlphaLynxApiClient, resolveRuntimeApiOrigin } from "@alphalynx/sdk";
import { Badge, Button, Card, CardContent, CardHeader, CardTitle, LynxLogo, Skeleton, asStr } from "@alphalynx/ui";
import { AlertOctagon, ShieldCheck } from "lucide-react";
import { useParams } from "next/navigation";
import { useEffect, useMemo, useState, type ReactElement } from "react";

export default function PublicVerifyTrackRecordPage(): ReactElement {
  const params = useParams<{ token: string }>();
  const shareToken = typeof params.token === "string" ? params.token : "";

  const apiClient = useMemo(
    () =>
      new AlphaLynxApiClient({
        baseUrl: resolveRuntimeApiOrigin(),
        getToken: () => null,
      }),
    []
  );

  const [loading, setLoading] = useState(true);
  const [payloadData, setPayloadData] = useState<{
    verification?: Record<string, unknown>;
    record?: Record<string, unknown>;
  } | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [customJson, setCustomJson] = useState("");
  const [customCheckResult, setCustomCheckResult] = useState<Record<string, unknown> | null>(null);

  useEffect(() => {
    if (!shareToken) {
      setLoading(false);
      return;
    }
    let cancelled = false;
    void apiClient
      .verifyPublicTrackRecord(shareToken)
      .then((res) => {
        if (!cancelled) {
          setPayloadData(res.data);
          if ("record" in res.data) {
            setCustomJson(JSON.stringify((res.data as { record: unknown }).record, null, 2));
          }
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setErrorMsg(err instanceof Error ? err.message : "无法读取业绩核验凭证");
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [apiClient, shareToken]);

  const handleVerifyPasted = async (): Promise<void> => {
    try {
      const parsed = JSON.parse(customJson) as Record<string, unknown>;
      const res = await apiClient.verifyTrackRecordPayload(parsed);
      setCustomCheckResult(res.data);
    } catch (err) {
      setCustomCheckResult({
        valid: false,
        tampered: true,
        reason: err instanceof Error ? err.message : "JSON 格式非法",
      });
    }
  };

  const verification = payloadData?.verification;
  const record = payloadData?.record;
  const isValid = Boolean(verification?.valid);

  return (
    <div className="min-h-screen bg-[#0A0B0F] px-4 py-10 text-[var(--lynx-text)]">
      <div className="mx-auto max-w-3xl space-y-6">
        <div className="flex items-center justify-between">
          <LynxLogo variant="color" size={32} />
          <Badge variant="cyan">公开只读防篡改核验页</Badge>
        </div>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              {isValid ? (
                <ShieldCheck className="h-5 w-5 text-[#16C784]" />
              ) : (
                <AlertOctagon className="h-5 w-5 text-[#EA3943]" />
              )}
              AlphaLynx · 系统核验业绩真实性报告
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-xs">
            {loading ? (
              <Skeleton className="h-32 w-full" />
            ) : errorMsg ? (
              <p className="text-[#EA3943]">{errorMsg}</p>
            ) : record ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={record.is_simulated ? "warning" : "profit"}>
                    {asStr(record.env_badge)}
                  </Badge>
                  <Badge variant={isValid ? "profit" : "loss"}>
                    {isValid ? "HMAC-SHA256 签名未篡改" : "警告：内容已被篡改"}
                  </Badge>
                  <span className="text-[var(--lynx-text-muted)]">
                    策略：{asStr(record.strategy_code)} · 成交笔数：{asStr(record.total_fills)}
                  </span>
                </div>
                <div className="grid gap-3 sm:grid-cols-4">
                  <div className="rounded-lg border border-white/10 bg-black/30 p-3">
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">系统核验 ROI</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold text-[#16C784]">
                      {asStr(record.roi_pct)}%
                    </div>
                  </div>
                  <div className="rounded-lg border border-white/10 bg-black/30 p-3">
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">夏普比率</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold">{asStr(record.sharpe_ratio)}</div>
                  </div>
                  <div className="rounded-lg border border-white/10 bg-black/30 p-3">
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">最大回撤</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold text-amber-300">
                      -{asStr(record.max_drawdown_pct)}%
                    </div>
                  </div>
                  <div className="rounded-lg border border-white/10 bg-black/30 p-3">
                    <div className="text-[10px] text-[var(--lynx-text-muted)]">运行天数</div>
                    <div className="lynx-mono-num mt-1 text-lg font-bold">{asStr(record.running_days)} 天</div>
                  </div>
                </div>
              </>
            ) : null}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-sm">独立载荷验真器（修改任意数字即可测试篡改告警）</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <textarea
              rows={8}
              value={customJson}
              onChange={(e) => {
                setCustomJson(e.target.value);
              }}
              className="lynx-mono-num w-full rounded-xl border border-white/10 bg-black/35 p-3 text-[11px]"
            />
            <div className="flex items-center justify-between">
              <Button size="sm" variant="primary" onClick={() => void handleVerifyPasted()}>
                校验 HMAC 完整性
              </Button>
              {customCheckResult ? (
                <Badge variant={customCheckResult.valid ? "profit" : "loss"}>
                  {asStr(customCheckResult.reason)}
                </Badge>
              ) : null}
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
