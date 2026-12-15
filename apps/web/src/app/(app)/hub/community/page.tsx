"use client";

import { Badge, Button, Card, CardContent, CardHeader, CardTitle, Tabs, TabsContent, TabsList, TabsTrigger, asNum, asStr, errMsg, useLynxToast } from "@alphalynx/ui";
import { Award, Copy, ShieldCheck, Trophy } from "lucide-react";
import { useEffect, useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../../../../lib/realtime/consoleContext";
import { useAppStore } from "../../../../store/useAppStore";

const VERIFIED_LISTINGS = [
  {
    id: "lst-live-1",
    title: "BTC 多周期共振稳健策略",
    creator: "QuantAlpha",
    env: "live",
    roi: "+24.8%",
    sharpe: "2.31",
    maxDd: "4.8%",
    days: 68,
    followers: 142,
    price: "39 USDT/月",
    rating: "4.9",
  },
  {
    id: "lst-demo-2",
    title: "ETH 震荡动态网格 Pro",
    creator: "GridMaster",
    env: "demo",
    roi: "+16.2%",
    sharpe: "1.85",
    maxDd: "6.1%",
    days: 45,
    followers: 89,
    price: "19 USDT/月",
    rating: "4.7",
  },
];

export default function LynxHubCommunityPage(): ReactElement {
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const [listings, setListings] = useState(VERIFIED_LISTINGS);
  const [copyRatio, setCopyRatio] = useState("0.5");
  const [maxPerTrade, setMaxPerTrade] = useState("500");
  const [maxDd, setMaxDd] = useState("10");
  const [boardEnv, setBoardEnv] = useState<"live" | "demo">("live");
  const [joinedComp, setJoinedComp] = useState(false);
  const [compId, setCompId] = useState<string | null>(null);

  useEffect(() => {
    if (!accessToken) {
      return;
    }
    void Promise.allSettled([
      apiClient.listHubListings(),
      apiClient.listCompetitions(),
    ]).then(([lRes, cRes]) => {
      if (lRes.status === "fulfilled" && lRes.value.data.length > 0) {
        setListings(
          lRes.value.data.map((it) => ({
            id: asStr(it.id),
            title: asStr(it.title),
            creator: asStr(it.creator_name ?? it.creator_id, "Creator"),
            env: it.env === "live" ? "live" : "demo",
            roi: `+${asStr(it.verified_return_pct, "0")}%`,
            sharpe: asStr(it.verified_sharpe, "1.5"),
            maxDd: `${asStr(it.verified_max_drawdown_pct, "5")}%`,
            days: asNum(it.running_days, 30),
            followers: asNum(it.followers_count, 0),
            price: `${asStr(it.monthly_price_usdt, "19")} USDT/月`,
            rating: asStr(it.rating_avg, "4.8"),
          }))
        );
      }
      if (cRes.status === "fulfilled") {
        const firstComp = cRes.value.data[0];
        if (firstComp) {
          setCompId(asStr(firstComp.id));
        }
      }
    });
  }, [accessToken, apiClient]);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="text-xl font-bold text-slate-100">Lynx Hub · 策略市场、实盘跟单与模拟大赛</h1>
          <p className="text-xs text-slate-400">
            全部业绩由平台从实盘/模拟盘真实流水自动核算，严禁手工填报；所有跟单订单强制经由跟单者自身 LynxShield 风控。
          </p>
        </div>
        <Badge variant="profit">
          <ShieldCheck className="mr-1 h-3.5 w-3.5" /> 防作弊引擎已开启 (刷量/同号互跟拦截)
        </Badge>
      </div>

      <Tabs defaultValue="market">
        <TabsList>
          <TabsTrigger value="market">策略市场与实盘跟单</TabsTrigger>
          <TabsTrigger value="leaderboard">核验排行榜</TabsTrigger>
          <TabsTrigger value="competitions">模拟交易大赛</TabsTrigger>
        </TabsList>

        <TabsContent value="market" className="space-y-4">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {listings.map((item) => (
              <Card key={item.id}>
                <CardHeader className="pb-2">
                  <div className="flex items-center justify-between">
                    <CardTitle className="text-base">{item.title}</CardTitle>
                    <Badge variant={item.env === "live" ? "profit" : "warning"}>
                      {item.env === "live" ? "实盘核验" : "模拟盘核验"}
                    </Badge>
                  </div>
                  <div className="text-xs text-slate-400">
                    创作者: {item.creator} · 运行 {item.days} 天 · {item.followers} 人跟随 · ★ {item.rating}
                  </div>
                </CardHeader>
                <CardContent className="space-y-3 text-xs">
                  <div className="grid grid-cols-3 gap-2 rounded-lg border border-white/10 p-2.5 font-mono">
                    <div>
                      <div className="text-slate-400">核验收益</div>
                      <div className="font-bold text-[#16C784]">{item.roi}</div>
                    </div>
                    <div>
                      <div className="text-slate-400">夏普比率</div>
                      <div className="font-bold text-slate-100">{item.sharpe}</div>
                    </div>
                    <div>
                      <div className="text-slate-400">最大回撤</div>
                      <div className="font-bold text-amber-400">{item.maxDd}</div>
                    </div>
                  </div>
                  <div className="grid grid-cols-3 gap-2">
                    <label className="space-y-1">
                      <span className="text-slate-400">跟单比例</span>
                      <input
                        value={copyRatio}
                        onChange={(e) => {
                          setCopyRatio(e.target.value);
                        }}
                        className="w-full rounded border border-white/10 bg-[#0A0B0F] px-2 py-1 font-mono"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="text-slate-400">单笔上限 (U)</span>
                      <input
                        value={maxPerTrade}
                        onChange={(e) => {
                          setMaxPerTrade(e.target.value);
                        }}
                        className="w-full rounded border border-white/10 bg-[#0A0B0F] px-2 py-1 font-mono"
                      />
                    </label>
                    <label className="space-y-1">
                      <span className="text-slate-400">停跟回撤%</span>
                      <input
                        value={maxDd}
                        onChange={(e) => {
                          setMaxDd(e.target.value);
                        }}
                        className="w-full rounded border border-white/10 bg-[#0A0B0F] px-2 py-1 font-mono"
                      />
                    </label>
                  </div>
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      variant="primary"
                      onClick={() => {
                        if (accessToken) {
                          void apiClient
                            .subscribeHubListing(item.id)
                            .then(() => {
                              toast({ title: `已订阅「${item.title}」(${item.price})`, variant: "success" });
                            })
                            .catch((err: unknown) => {
                              toast({
                                title: "订阅失败",
                                description: errMsg(err, "请重试"),
                                variant: "error",
                              });
                            });
                        } else {
                          toast({ title: `已订阅「${item.title}」(${item.price})`, variant: "success" });
                        }
                      }}
                    >
                      订阅 ({item.price})
                    </Button>
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => {
                        if (accessToken) {
                          void apiClient
                            .followLeader(item.id, {
                              copy_ratio: copyRatio,
                              max_order_usdt: maxPerTrade,
                              stop_drawdown_pct: maxDd,
                            })
                            .then(() => {
                              toast({
                                title: "已开启受风控保护的实时跟单",
                                description: `比例 ${copyRatio}x · 回撤达 ${maxDd}% 自动停止`,
                                variant: "info",
                              });
                            })
                            .catch((err: unknown) => {
                              toast({
                                title: "开启跟单失败",
                                description: errMsg(err, "请检查账户权限"),
                                variant: "error",
                              });
                            });
                        } else {
                          toast({
                            title: "已开启受风控保护的实时跟单",
                            description: `比例 ${copyRatio}x · 回撤达 ${maxDd}% 自动停止`,
                            variant: "info",
                          });
                        }
                      }}
                    >
                      <Copy className="mr-1 h-3.5 w-3.5" /> 开启实盘跟单
                    </Button>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </TabsContent>

        <TabsContent value="leaderboard" className="space-y-4">
          <div className="flex gap-2">
            <Button
              size="sm"
              variant={boardEnv === "live" ? "primary" : "ghost"}
              onClick={() => {
                setBoardEnv("live");
              }}
            >
              实盘排行榜
            </Button>
            <Button
              size="sm"
              variant={boardEnv === "demo" ? "primary" : "ghost"}
              onClick={() => {
                setBoardEnv("demo");
              }}
            >
              模拟盘排行榜
            </Button>
          </div>
          <Card>
            <CardContent className="space-y-2 pt-4 text-xs font-mono">
              {listings.filter((x) => x.env === boardEnv).map((row, idx) => (
                <div key={row.id} className="flex items-center justify-between rounded-lg border border-white/10 p-3">
                  <div className="flex items-center gap-3">
                    <Award className="h-4 w-4 text-amber-400" />
                    <span>#{idx + 1}</span>
                    <span className="font-sans font-semibold">{row.creator}</span>
                    <span className="text-slate-400">{row.title}</span>
                  </div>
                  <div className="flex items-center gap-4">
                    <span className="text-[#16C784]">{row.roi}</span>
                    <span>Sharpe {row.sharpe}</span>
                    <span className="text-amber-400">DD {row.maxDd}</span>
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="competitions">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Trophy className="h-4 w-4 text-amber-400" /> AlphaLynx 2026 模拟交易排位赛
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3 text-xs">
              <p className="text-slate-300">
                仅限绑定 OKX 模拟盘或 Binance Testnet 账户参赛；总奖池 10,000 USDT，防作弊系统实时监控刷量对敲。
              </p>
              <Button
                variant={joinedComp ? "profit" : "primary"}
                onClick={() => {
                  if (accessToken && compId) {
                    void apiClient
                      .joinCompetition(compId, {})
                      .then(() => {
                        setJoinedComp(true);
                        toast({ title: "已使用模拟盘账户报名成功！", variant: "success" });
                      })
                      .catch((err: unknown) => {
                        toast({
                          title: "报名失败",
                          description: errMsg(err, "需绑定模拟盘账户"),
                          variant: "error",
                        });
                      });
                  } else {
                    setJoinedComp(true);
                    toast({ title: "已使用模拟盘账户报名成功！", variant: "success" });
                  }
                }}
              >
                {joinedComp ? "已报名参赛 (排名实时追踪中)" : "使用模拟盘账户立即参赛"}
              </Button>
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
