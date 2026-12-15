import type { ReactElement } from "react";

export interface SimulationBadgeProps {
  environment: "demo" | "testnet" | "shadow";
}

const ENV_LABELS: Record<SimulationBadgeProps["environment"], string> = {
  demo: "官方模拟盘 · 真实API",
  testnet: "测试网 · 真实API",
  shadow: "本地影子盘 (无API)",
};

/**
 * 模拟盘醒目标识组件：所有模拟数据必须显式挂载，防止与实盘资金混淆。
 */
export function SimulationBadge({ environment }: SimulationBadgeProps): ReactElement {
  return (
    <span
      data-testid="simulation-badge"
      style={{
        display: "inline-flex",
        alignItems: "center",
        padding: "2px 8px",
        borderRadius: "4px",
        fontSize: "12px",
        fontWeight: 700,
        letterSpacing: "0.02em",
        color: "#0A0B0F",
        backgroundColor: "#F59E0B",
      }}
    >
      {ENV_LABELS[environment]}
    </span>
  );
}
