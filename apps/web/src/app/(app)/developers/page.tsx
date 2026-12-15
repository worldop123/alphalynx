"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, asNum, asStr, errMsg, useLynxToast } from "@alphalynx/ui";
import { Code2, KeyRound } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../store/useAppStore";

export default function DevelopersOpenApiPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [keyName, setKeyName] = useState("External Signal Client");
  const [scopes, setScopes] = useState<string[]>(["readonly", "radar_data"]);
  const [rateLimit, setRateLimit] = useState("120");
  const [issuedSecret, setIssuedSecret] = useState<string | null>(null);
  const [keys, setKeys] = useState<Array<{ key_id: string; name: string; scopes: string[]; rate: number }>>([]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void apiClient
      .listDeveloperKeys()
      .then((res) => {
        setKeys(
          res.data.map((k) => ({
            key_id: asStr(k.key_id ?? k.id),
            name: asStr(k.name),
            scopes: Array.isArray(k.scopes) ? k.scopes.map((s) => asStr(s)) : [],
            rate: asNum(k.rate_limit_per_min, 120),
          }))
        );
      })
      .catch(() => undefined);
  }, [accessToken, apiClient]);

  const handleCreateKey = async () => {
    if (accessToken) {
      try {
        const res = await apiClient.createDeveloperKey({
          name: keyName,
          scopes,
          rate_limit_per_min: Number(rateLimit || 120),
        });
        const d = res.data;
        setIssuedSecret(asStr(d.api_secret));
        setKeys((prev) => [
          {
            key_id: asStr(d.key_id),
            name: asStr(d.name, keyName),
            scopes: Array.isArray(d.scopes) ? d.scopes.map((s) => asStr(s)) : scopes,
            rate: asNum(d.rate_limit_per_min, Number(rateLimit || 120)),
          },
          ...prev,
        ]);
        toast({ title: "已生成 Open API Key（Secret 仅展示一次）", variant: "success" });
        return;
      } catch (err: unknown) {
        toast({
          title: "生成 Open API Key 失败",
          description: errMsg(err, "请重试"),
          variant: "error",
        });
        return;
      }
    }
    toast({
      title: "请先登录账号",
      description: "签发平台 HMAC API Key 需先登录有效账户",
      variant: "info",
    });
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-xl font-bold text-slate-100">
          <Code2 className="h-5 w-5 text-[#00E5FF]" /> 对外开放 API 与开发者中心
        </h1>
        <p className="text-xs text-slate-400">
          签发带作用域（readonly / bot_control / radar_data）与独立限流的平台 API Key，采用 HMAC-SHA256 防重放签名。
        </p>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-5">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-sm">
              <KeyRound className="h-4 w-4 text-[#00E5FF]" /> 生成平台 API Key
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <label className="block space-y-1">
              <span className="text-slate-400">Key 名称</span>
              <input
                value={keyName}
                onChange={(e) => {
                  setKeyName(e.target.value);
                }}
                className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2"
              />
            </label>
            <div className="space-y-1">
              <span className="text-slate-400">权限作用域 (Scopes)</span>
              <div className="flex flex-wrap gap-2">
                {["readonly", "bot_control", "radar_data"].map((s) => (
                  <label key={s} className="flex items-center gap-1.5 rounded border border-white/10 px-2 py-1">
                    <input
                      type="checkbox"
                      checked={scopes.includes(s)}
                      onChange={(e) => {
                        setScopes((prev) =>
                          e.target.checked ? [...prev, s] : prev.filter((x) => x !== s)
                        );
                      }}
                    />
                    <span className="font-mono">{s}</span>
                  </label>
                ))}
              </div>
            </div>
            <label className="block space-y-1">
              <span className="text-slate-400">每分钟独立限流 (RPM)</span>
              <input
                value={rateLimit}
                onChange={(e) => {
                  setRateLimit(e.target.value);
                }}
                className="w-full rounded-lg border border-white/10 bg-[#0A0B0F] px-3 py-2 font-mono"
              />
            </label>
            <Button variant="primary" className="w-full" onClick={() => void handleCreateKey()}>
              签发 API Key
            </Button>
            {issuedSecret && (
              <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-2.5 font-mono text-[11px] text-amber-300">
                Secret（仅展示一次）：{issuedSecret}
              </div>
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-7">
          <CardHeader>
            <CardTitle className="text-sm">HMAC 签名规范与接口文档 (/api/open/v1/*)</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <pre className="overflow-auto rounded-lg border border-white/10 bg-[#0A0B0F] p-3 font-mono text-[11px] text-cyan-300">
{`Headers:
  X-ALX-KEY: <key_id>
  X-ALX-TS: <unix_seconds>
  X-ALX-SIGN: hex(HMAC_SHA256(api_secret, "{ts}:{METHOD}:{path}:{body}"))

Endpoints:
  GET  /api/open/v1/account/summary      [scope: readonly]
  GET  /api/open/v1/radar/opportunities  [scope: radar_data]
  POST /api/open/v1/bots/{id}/control    [scope: bot_control]`}
            </pre>
            <div className="space-y-1.5">
              {keys.map((k) => (
                <div key={k.key_id} className="flex items-center justify-between rounded border border-white/10 px-3 py-2 font-mono">
                  <span>
                    {k.name} ({k.key_id})
                  </span>
                  <div className="flex gap-1">
                    {k.scopes.map((sc) => (
                      <Badge key={sc} variant="info">
                        {sc}
                      </Badge>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
