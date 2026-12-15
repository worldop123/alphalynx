import type { ReactElement } from "react";

export type WsConnectionState = "connected" | "connecting" | "reconnecting" | "disconnected";

export interface ConnectionStatusPillProps {
  state: WsConnectionState;
  latencyMs: number | null;
  lastSeq?: number | null;
}

const STATE_CONFIG: Record<WsConnectionState, { label: string; dotColor: string }> = {
  connected: { label: "WS 实时连接", dotColor: "#16C784" },
  connecting: { label: "WS 连接中", dotColor: "#F59E0B" },
  reconnecting: { label: "WS 断档恢复中", dotColor: "#F59E0B" },
  disconnected: { label: "WS 已断开", dotColor: "#EA3943" },
};

/**
 * 实时连接状态与延迟显示组件（P95 目标 < 500ms）。
 */
export function ConnectionStatusPill({
  state,
  latencyMs,
  lastSeq,
}: ConnectionStatusPillProps): ReactElement {
  const cfg = STATE_CONFIG[state];
  const latencyColor = latencyMs === null ? "#94A3B8" : latencyMs < 500 ? "#16C784" : "#F59E0B";

  return (
    <div
      data-testid="ws-connection-pill"
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "8px",
        padding: "4px 10px",
        borderRadius: "9999px",
        border: "1px solid rgba(148,163,184,0.22)",
        backgroundColor: "rgba(18,20,28,0.9)",
        fontSize: "12px",
        color: "#E2E8F0",
      }}
    >
      <span
        style={{
          width: "8px",
          height: "8px",
          borderRadius: "9999px",
          backgroundColor: cfg.dotColor,
          display: "inline-block",
        }}
      />
      <span>{cfg.label}</span>
      {latencyMs !== null && (
        <span style={{ color: latencyColor, fontWeight: 600 }}>{latencyMs}ms</span>
      )}
      {lastSeq !== undefined && lastSeq !== null && (
        <span style={{ color: "#64748B", fontSize: "11px" }}>#{lastSeq}</span>
      )}
    </div>
  );
}
