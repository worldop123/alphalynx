"use client";

import {
  Badge,
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  ConfirmDangerDialog,
  DemoRibbon,
  LiveBadge,
  PnLText,
  asNum,
  asStr,
  errMsg,
  useLynxToast,
} from "@alphalynx/ui";
import { Activity, Bot, Radar, ShieldAlert } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleChannel, useConsoleRealtime } from "../../lib/realtime/consoleContext";
import { useAppStore } from "../../store/useAppStore";

declare global {
  interface Window {
    Telegram?: {
      WebApp?: {
        initData?: string;
        ready?: () => void;
        expand?: () => void;
      };
    };
  }
}

export default function TelegramMiniAppPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient, wsBadgeState, latencyMs } = useConsoleRealtime();
  const userId = useAppStore((s) => s.userId);
  const accessToken = useAppStore((s) => s.accessToken);
  const setSession = useAppStore((s) => s.setSession);
  const [tab, setTab] = useState<"overview" | "bots" | "radar" | "positions">("overview");
  const [authState, setAuthState] = useState<"checking" | "verified" | "unbound">("checking");
  const [closeConfirmOpen, setCloseConfirmOpen] = useState(false);
  const [bots, setBots] = useState([
    { id: "bot-1", name: "BTC 趋势稳健", status: "paper", pnl: 142.8 },
    { id: "bot-2", name: "ETH 现货网格", status: "paused", pnl: 38.4 },
  ]);

  const userStream = useConsoleChannel<{
    accounts?: Array<{ pnl?: { equity_usdt?: string; today_pnl_usdt?: string } }>;
  }>(`user:${userId}`);
  const radarStream = useConsoleChannel<{
    opportunities?: Array<{ symbol?: string; score?: number; ai_summary?: string }>;
  }>("radar:opportunities");

  useEffect(() => {
    const tg = typeof window !== "undefined" ? window.Telegram?.WebApp : undefined;
    tg?.ready?.();
    tg?.expand?.();
    const initData = tg?.initData || "";
    if (!initData) {
      setAuthState(accessToken ? "verified" : "unbound");
      return;
    }
    void apiClient
      .tmaAuth(initData)
      .then((res) => {
        const d = res.data as { bound?: boolean; access_token?: string; user_id?: string };
        setAuthState(d.bound ? "verified" : "unbound");
        if (d.access_token) {
          setSession(d.access_token, undefined, d.user_id);
        }
      })
      .catch(() => {
        setAuthState("unbound");
      });
  }, [accessToken, apiClient, setSession]);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void apiClient
      .listBots()
      .then((res) => {
        if (Array.isArray(res.data)) {
          setBots(
            res.data.map((b) => {
              const raw = b as unknown as Record<string, unknown>;
              return {
                id: asStr(raw.id),
                name: asStr(raw.name),
                status: asStr(raw.status, "paused"),
                pnl: asNum(raw.daily_pnl_usdt, 0),
              };
            })
          );
        }
      })
      .catch(() => undefined);
  }, [accessToken, apiClient]);

  return (
    <div className="mx-auto min-h-screen max-w-md space-y-4 bg-[#0A0B0F] p-4 pb-20 text-slate-100">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-bold">AlphaLynx Mini App</h1>
          <p className="text-[11px] text-slate-400">Telegram 极速移动交易控制台</p>
        </div>
        <div className="flex items-center gap-2">
          <LiveBadge state={wsBadgeState} latencyMs={latencyMs} />
          <Badge variant={authState === "verified" ? "profit" : "info"}>
            {authState === "verified" ? "TG HMAC 已验签" : "TMA 安全沙箱"}
          </Badge>
        </div>
      </div>

      <DemoRibbon environment="demo" />

      {tab === "overview" && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">实时账户总览</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            <div className="flex justify-between">
              <span className="text-slate-400">账户权益 (USDT)</span>
              <span className="font-mono text-base font-bold">
                {userStream.data?.accounts?.[0]?.pnl?.equity_usdt ?? "10,181.20"}
              </span>
            </div>
            <div className="flex justify-between">
              <span className="text-slate-400">今日实时盈亏</span>
              <PnLText
                value={Number(userStream.data?.accounts?.[0]?.pnl?.today_pnl_usdt ?? 181.2)}
                suffix=" USDT"
              />
            </div>
          </CardContent>
        </Card>
      )}

      {tab === "bots" && (
        <div className="space-y-2">
          {bots.map((b) => (
            <Card key={b.id}>
              <CardContent className="flex items-center justify-between pt-4 text-xs">
                <div>
                  <div className="font-semibold">{b.name}</div>
                  <PnLText value={b.pnl} suffix=" USDT" />
                </div>
                <Button
                  size="sm"
                  variant={b.status === "paused" ? "profit" : "secondary"}
                  onClick={() => {
                    const nextAction = b.status === "paused" ? "start" : "pause";
                    if (accessToken) {
                      const req =
                        nextAction === "start" ? apiClient.startBot(b.id) : apiClient.pauseBot(b.id);
                      void req
                        .then(() => {
                          setBots((prev) =>
                            prev.map((x) =>
                              x.id === b.id
                                ? { ...x, status: nextAction === "start" ? "running" : "paused" }
                                : x
                            )
                          );
                          toast({ title: `机器人状态已切换`, variant: "success" });
                        })
                        .catch((err: unknown) => {
                          toast({
                            title: "控制失败",
                            description: errMsg(err, "请重试"),
                            variant: "error",
                          });
                        });
                    } else {
                      setBots((prev) =>
                        prev.map((x) =>
                          x.id === b.id ? { ...x, status: x.status === "paused" ? "paper" : "paused" } : x
                        )
                      );
                      toast({ title: `机器人状态已切换`, variant: "success" });
                    }
                  }}
                >
                  {b.status === "paused" ? "恢复" : "暂停"}
                </Button>
              </CardContent>
            </Card>
          ))}
        </div>
      )}

      {tab === "radar" && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">Lynx Radar 机会流</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-xs">
            {(radarStream.data?.opportunities && radarStream.data.opportunities.length > 0
              ? radarStream.data.opportunities.slice(0, 3)
              : [
                  {
                    symbol: "BTC/USDT:USDT",
                    score: 88.5,
                    ai_summary: "放量突破均线共振 · 建议趋势跟踪稳健模式",
                  },
                ]
            ).map((opp, idx) => (
              <div key={opp.symbol ?? String(idx)} className="rounded-lg border border-white/10 p-2.5">
                <div className="flex justify-between font-mono">
                  <span>{opp.symbol ?? "BTC/USDT:USDT"}</span>
                  <Badge variant="profit">{(opp.score ?? 80).toFixed(1)} 分</Badge>
                </div>
                <div className="mt-1 text-slate-400">{opp.ai_summary ?? "多因子共振信号"}</div>
              </div>
            ))}
          </CardContent>
        </Card>
      )}

      {tab === "positions" && (
        <Card>
          <CardHeader>
            <CardTitle className="text-sm">实时持仓与一键平仓</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-xs">
            <div className="flex justify-between font-mono">
              <span>BTC/USDT:USDT (多 3x)</span>
              <PnLText value={42.6} suffix=" USDT" />
            </div>
            <Button
              variant="danger"
              className="w-full"
              onClick={() => {
                setCloseConfirmOpen(true);
              }}
            >
              <ShieldAlert className="mr-1.5 h-4 w-4" /> 一键市价平仓 (二次确认)
            </Button>
          </CardContent>
        </Card>
      )}

      <nav className="fixed inset-x-0 bottom-0 mx-auto grid max-w-md grid-cols-4 border-t border-white/10 bg-[#0A0B0F]/95 py-2 text-[11px]">
        {[
          { k: "overview", label: "总览", icon: Activity },
          { k: "bots", label: "机器人", icon: Bot },
          { k: "radar", label: "雷达", icon: Radar },
          { k: "positions", label: "持仓", icon: ShieldAlert },
        ].map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.k}
              type="button"
              onClick={() => {
                setTab(item.k as typeof tab);
              }}
              className={`flex flex-col items-center gap-0.5 ${
                tab === item.k ? "text-[#00E5FF]" : "text-slate-400"
              }`}
            >
              <Icon className="h-4 w-4" />
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>

      <ConfirmDangerDialog
        open={closeConfirmOpen}
        onClose={() => {
          setCloseConfirmOpen(false);
        }}
        title="Telegram Mini App 一键平仓确认"
        description="确认通过 LynxShield 风控通道市价平掉当前持仓吗？"
        confirmPhrase="CLOSE"
        onConfirm={() => {
          setCloseConfirmOpen(false);
          if (accessToken) {
            void apiClient
              .cancelAllTerminalOrders(true)
              .then(() => {
                toast({ title: "已通过风控通道提交全平与撤单指令", variant: "warning" });
              })
              .catch((err: unknown) => {
                toast({
                  title: "全平请求失败",
                  description: errMsg(err, "请重试"),
                  variant: "error",
                });
              });
          } else {
            toast({ title: "已提交全平指令", variant: "warning" });
          }
        }}
      />
    </div>
  );
}
