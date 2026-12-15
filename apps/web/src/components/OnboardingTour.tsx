"use client";

import { Badge, Button, Dialog, Stepper, useLynxToast } from "@alphalynx/ui";
import { ArrowRight, KeyRound, Radar, ShieldCheck, Sparkles, Zap } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useState, type ReactElement } from "react";
import { useConsoleRealtime } from "../lib/realtime/consoleContext";
import { useAppStore } from "../store/useAppStore";

const TOUR_STEPS = [
  {
    id: "shadow",
    title: "第 1 步 · 不用绑交易所，10 秒用系统 10,000 模拟 U 试跑",
    desc: "不确定好不好用？完全不需要先去交易所申请 API！系统内置 10,000 虚拟 USDT 影子盘，直接按真实市场实时行情帮你试跑机器人，零本金风险。",
    href: "/bots/create",
    cta: "手动选策略体验",
    icon: Zap,
  },
  {
    id: "radar",
    title: "第 2 步 · 逛逛「机会雷达」，看懂今天大家在关注什么",
    desc: "雷达每十几秒扫描一次全市场活跃币种，把涨幅、成交额和资金费率打分排好序。哪怕是新手也能一眼看懂，不再对着几百个币发懵。",
    href: "/radar",
    cta: "去看看今日机会",
    icon: Radar,
  },
  {
    id: "risk",
    title: "第 3 步 · 每笔交易都带「安全带」，绝不碰你的提现权限",
    desc: "绑定自己交易所时，系统会自动拦截带「提现权限」的钥匙，且自带每日最大亏损自动停机保护，帮你管住手、守住本金。",
    href: "/accounts",
    cta: "以后再绑交易所 API",
    icon: ShieldCheck,
  },
] as const;

/**
 * 新手友好引导弹窗：突出 10,000 模拟 U 零门槛一键试跑，关闭后记住状态不重复打扰。
 */
export function OnboardingTour(): ReactElement | null {
  const router = useRouter();
  const { toast } = useLynxToast();
  const { apiClient } = useConsoleRealtime();
  const accessToken = useAppStore((s) => s.accessToken);
  const onboardingDone = useAppStore((s) => s.onboardingDone);
  const setOnboardingDone = useAppStore((s) => s.setOnboardingDone);
  const setEnvironment = useAppStore((s) => s.setEnvironment);
  const [stepIdx, setStepIdx] = useState(0);
  const [launching, setLaunching] = useState(false);

  if (onboardingDone) {
    return null;
  }

  const current = TOUR_STEPS[stepIdx] ?? TOUR_STEPS[0];
  const Icon = current.icon;

  const handleInstantTry = async (): Promise<void> => {
    if (!accessToken) {
      setOnboardingDone(true);
      router.push("/bots/create");
      return;
    }
    setLaunching(true);
    try {
      const res = await apiClient.quickShadowDemo({
        symbol: "BTC/USDT:USDT",
        strategy_code: "spot_grid",
        trading_mode: "steady",
        allocated_equity_usdt: "1000",
      });
      setEnvironment("shadow");
      setOnboardingDone(true);
      toast({
        title: "🎉 模拟盘机器人已开始运行！",
        description: "已从系统赠送的 10,000 模拟 U 中划出 1,000U 试跑 BTC 稳健网格。",
        variant: "success",
      });
      router.push(`/bots/${res.data.id}`);
    } catch (err) {
      toast({
        title: "暂时未能直接启动试跑",
        description: err instanceof Error ? err.message : "请前往创建页挑选模板启动",
        variant: "error",
      });
    } finally {
      setLaunching(false);
    }
  };

  return (
    <Dialog
      open={!onboardingDone}
      onClose={() => {
        setOnboardingDone(true);
      }}
      title="欢迎来到 AlphaLynx · 灵犀"
      description="不用先绑 API，10 秒用系统赠送的 10,000 模拟 U 真实体验"
    >
      <div data-testid="onboarding-tour" className="space-y-4">
        <Stepper
          steps={TOUR_STEPS.map((st, idx) => ({
            id: st.id,
            label: `第 ${String(idx + 1)} 步`,
            status: idx < stepIdx ? "done" : idx === stepIdx ? "active" : "pending",
          }))}
        />

        <div className="rounded-xl border border-[#00E5FF]/35 bg-[#00E5FF]/5 p-4">
          <div className="flex items-center gap-2 text-sm font-bold text-[#00E5FF]">
            <Icon className="h-4 w-4 shrink-0" />
            <span>{current.title}</span>
          </div>
          <p className="mt-2 text-xs leading-relaxed text-[var(--lynx-text)]/85">{current.desc}</p>
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <Badge variant="profit">10,000 模拟 U 免费体验</Badge>
            <Link
              href={current.href}
              onClick={() => {
                setOnboardingDone(true);
              }}
              className="inline-flex min-h-[36px] items-center gap-1 text-xs font-semibold text-[#00E5FF] hover:underline"
            >
              <KeyRound className="h-3.5 w-3.5" />
              <span>{current.cta}</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </Link>
          </div>
        </div>

        <button
          type="button"
          disabled={launching}
          onClick={() => {
            void handleInstantTry();
          }}
          className="flex min-h-[44px] w-full items-center justify-center gap-2 rounded-xl bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] px-4 py-2.5 text-sm font-bold text-[#0A0B0F] shadow-lg shadow-[#00E5FF]/20 transition-opacity hover:opacity-95 disabled:opacity-60"
        >
          <Sparkles className="h-4 w-4" />
          <span>{launching ? "正在准备 10,000 模拟 U 试跑..." : "不用绑 API，用 10,000 模拟 U 一键试跑"}</span>
        </button>

        <div className="flex items-center justify-between pt-1">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setOnboardingDone(true);
            }}
          >
            先逛逛，跳过引导
          </Button>
          <div className="flex items-center gap-2">
            {stepIdx > 0 ? (
              <Button
                variant="outline"
                size="sm"
                onClick={() => {
                  setStepIdx((i) => Math.max(0, i - 1));
                }}
              >
                上一步
              </Button>
            ) : null}
            {stepIdx < TOUR_STEPS.length - 1 ? (
              <Button
                variant="primary"
                size="sm"
                onClick={() => {
                  setStepIdx((i) => Math.min(TOUR_STEPS.length - 1, i + 1));
                }}
              >
                下一步
              </Button>
            ) : (
              <Button
                variant="profit"
                size="sm"
                onClick={() => {
                  setOnboardingDone(true);
                }}
              >
                我知道了
              </Button>
            )}
          </div>
        </div>
      </div>
    </Dialog>
  );
}
