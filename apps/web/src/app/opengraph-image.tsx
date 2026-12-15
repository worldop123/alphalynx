import { ImageResponse } from "next/og";

export const runtime = "edge";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";
export const alt = "AlphaLynx · 灵犀 | 洞见先机，纪律执行";

export default function OpenGraphImage(): ImageResponse {
  return new ImageResponse(
    (
      <div
        style={{
          width: "100%",
          height: "100%",
          display: "flex",
          flexDirection: "column",
          justifyContent: "space-between",
          padding: "64px",
          backgroundColor: "#0A0B0F",
          backgroundImage:
            "radial-gradient(circle at 15% 15%, rgba(0, 229, 255, 0.22), transparent 45%), radial-gradient(circle at 85% 85%, rgba(124, 58, 237, 0.25), transparent 50%)",
          color: "#F8FAFC",
          fontFamily: "sans-serif",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "18px" }}>
          <div
            style={{
              width: "56px",
              height: "56px",
              borderRadius: "14px",
              background: "linear-gradient(135deg, #00E5FF 0%, #7C3AED 100%)",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              fontSize: "26px",
              fontWeight: 900,
              color: "#0A0B0F",
            }}
          >
            AL
          </div>
          <div style={{ display: "flex", flexDirection: "column" }}>
            <span style={{ fontSize: "28px", fontWeight: 800 }}>AlphaLynx · 灵犀</span>
            <span style={{ fontSize: "16px", color: "#94A3B8" }}>Non-Custodial AI Quant SaaS</span>
          </div>
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: "16px" }}>
          <div
            style={{
              fontSize: "64px",
              fontWeight: 900,
              lineHeight: 1.1,
              background: "linear-gradient(90deg, #00E5FF 0%, #7C3AED 100%)",
              backgroundClip: "text",
              color: "transparent",
            }}
          >
            洞见先机，纪律执行
          </div>
          <div style={{ fontSize: "28px", color: "#CBD5E1" }}>
            See the Alpha. Trade with Discipline.
          </div>
        </div>

        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            borderTop: "1px solid rgba(148, 163, 184, 0.2)",
            paddingTop: "24px",
            fontSize: "18px",
            color: "#94A3B8",
          }}
        >
          <span>Lynx Radar · Lynx Council · Lynx Shield · Lynx Lab</span>
          <span style={{ color: "#16C784", fontWeight: 700 }}>API 无提现权限 · 硬核风控一票否决</span>
        </div>
      </div>
    ),
    { ...size }
  );
}
