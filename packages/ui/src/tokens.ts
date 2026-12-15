/**
 * AlphaLynx · 灵犀 品牌设计令牌（Design Tokens）
 * 严格遵循 PROJECT_SPEC.md 视觉规范，供 web 与 admin 共用。
 */
export const BRAND_TOKENS = {
  brandName: "AlphaLynx · 灵犀",
  sloganZh: "洞见先机，纪律执行",
  sloganEn: "See the Alpha. Trade with Discipline.",
  colors: {
    cyan: "#00E5FF",
    purple: "#7C3AED",
    background: "#0A0B0F",
    surface: "#12141C",
    surfaceElevated: "#181B26",
    border: "rgba(148, 163, 184, 0.14)",
    borderStrong: "rgba(148, 163, 184, 0.26)",
    profit: "#16C784",
    loss: "#EA3943",
    warning: "#F59E0B",
    info: "#38BDF8",
    textPrimary: "#F8FAFC",
    textMuted: "#94A3B8",
    lightBackground: "#F6F8FC",
    lightSurface: "#FFFFFF",
    lightTextPrimary: "#0F172A",
    lightTextMuted: "#475569",
  },
  fonts: {
    sans: "'Inter', 'PingFang SC', 'Microsoft YaHei', system-ui, -apple-system, sans-serif",
    mono: "'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
  },
  spacing: {
    xs: "0.25rem",
    sm: "0.5rem",
    md: "1rem",
    lg: "1.5rem",
    xl: "2rem",
    "2xl": "3rem",
  },
  radii: {
    sm: "0.375rem",
    md: "0.625rem",
    lg: "0.875rem",
    xl: "1.125rem",
    full: "9999px",
  },
  shadows: {
    glassDark: "0 16px 40px -16px rgba(0, 0, 0, 0.7), inset 0 1px 0 0 rgba(255, 255, 255, 0.06)",
    glassLight: "0 12px 32px -12px rgba(15, 23, 42, 0.08), inset 0 1px 0 0 rgba(255, 255, 255, 0.9)",
    cyanGlow: "0 0 28px -6px rgba(0, 229, 255, 0.35)",
    purpleGlow: "0 0 28px -6px rgba(124, 58, 237, 0.35)",
  },
  glass: {
    darkBg: "rgba(18, 20, 28, 0.72)",
    lightBg: "rgba(255, 255, 255, 0.78)",
    backdrop: "blur(16px) saturate(160%)",
  },
  gradient: "linear-gradient(135deg, #00E5FF 0%, #7C3AED 100%)",
} as const;

export type ThemeMode = "dark" | "light";
