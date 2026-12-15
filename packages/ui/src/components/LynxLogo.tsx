import { useId, type ReactElement } from "react";
import { cn } from "../utils";

export type LynxLogoVariant = "color" | "mono" | "icon";

export interface LynxLogoProps {
  variant?: LynxLogoVariant;
  size?: number;
  className?: string;
  showSlogan?: boolean;
}

/**
 * AlphaLynx · 灵犀 矢量 SVG 品牌占位 Logo：
 * - 几何多边形猞猁头部侧影
 * - 耳尖嵌入标准 K 线（阳线实体 + 上下影线）结构
 * - 眼部采用雷达扫描同心光圈与扫描扇区
 * - 支持 color（电光青→电紫渐变）、mono（单色）与 icon（纯图标）三种版本
 */
export function LynxLogo({
  variant = "color",
  size = 40,
  className,
  showSlogan = false,
}: LynxLogoProps): ReactElement {
  const uid = useId().replace(/:/g, "");
  const gradId = `lynx-grad-${uid}`;
  const eyeGlowId = `lynx-eye-${uid}`;

  const isMono = variant === "mono";
  const strokePrimary = isMono ? "currentColor" : `url(#${gradId})`;
  const accentCyan = isMono ? "currentColor" : "#00E5FF";
  const accentPurple = isMono ? "currentColor" : "#7C3AED";

  const mark = (
    <svg
      width={size}
      height={size}
      viewBox="0 0 64 64"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      role="img"
      aria-label="AlphaLynx Logo"
      className="shrink-0"
    >
      <defs>
        <linearGradient id={gradId} x1="8" y1="6" x2="58" y2="58" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor="#00E5FF" />
          <stop offset="100%" stopColor="#7C3AED" />
        </linearGradient>
        <radialGradient id={eyeGlowId} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#00E5FF" stopOpacity="0.95" />
          <stop offset="100%" stopColor="#7C3AED" stopOpacity="0.1" />
        </radialGradient>
      </defs>

      {/* 外框科技斜切护盾 */}
      <polygon
        points="14,56 8,42 12,24 18,16 32,20 46,16 54,32 48,46 34,56"
        stroke={strokePrimary}
        strokeWidth="2"
        strokeLinejoin="round"
        fill={isMono ? "none" : "rgba(0, 229, 255, 0.04)"}
      />

      {/* 几何猞猁头部侧影轮廓（耳根 → 眉骨 → 鼻梁 → 下颌鬃毛） */}
      <polyline
        points="14,50 18,38 16,22 28,28 42,27 52,36 47,42 39,45 31,54"
        stroke={strokePrimary}
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* 面部几何折线纹理 */}
      <polyline
        points="18,38 28,39 34,46"
        stroke={accentPurple}
        strokeWidth="1.5"
        strokeOpacity={isMono ? 0.65 : 0.85}
        strokeLinecap="round"
      />
      <line
        x1="28"
        y1="28"
        x2="24"
        y2="46"
        stroke={accentPurple}
        strokeWidth="1.3"
        strokeOpacity={isMono ? 0.45 : 0.65}
      />

      {/* 左耳尖 K 线形态（上影线 + K 线实体 + 下影线） */}
      <line x1="16" y1="4" x2="16" y2="22" stroke={accentCyan} strokeWidth="1.6" />
      <rect
        x="13"
        y="8"
        width="6"
        height="10"
        rx="1"
        fill={accentCyan}
        fillOpacity={isMono ? 0.85 : 0.92}
      />

      {/* 右耳尖 K 线形态 */}
      <line x1="45" y1="6" x2="45" y2="22" stroke={accentPurple} strokeWidth="1.6" />
      <rect
        x="42"
        y="10"
        width="6"
        height="8"
        rx="1"
        stroke={strokePrimary}
        strokeWidth="1.6"
        fill={isMono ? "none" : "#12141C"}
      />

      {/* 眼睛：雷达扫描同心光圈 + 扫频扇区 + 核心焦点 */}
      <circle
        cx="36"
        cy="34"
        r="5.8"
        stroke={accentCyan}
        strokeWidth="1.3"
        strokeDasharray="3 2"
      />
      <circle
        cx="36"
        cy="34"
        r="3.2"
        fill={isMono ? "currentColor" : `url(#${eyeGlowId})`}
        fillOpacity={isMono ? 0.25 : 1}
        stroke={accentCyan}
        strokeWidth="1.1"
      />
      <path d="M36 34 L41 31.5" stroke={accentCyan} strokeWidth="1.4" strokeLinecap="round" />
      <circle cx="36" cy="34" r="1.4" fill={accentCyan} />
    </svg>
  );

  if (variant === "icon") {
    return (
      <span className={cn("inline-flex items-center justify-center", className)}>{mark}</span>
    );
  }

  return (
    <span className={cn("inline-flex items-center gap-2.5 select-none", className)}>
      {mark}
      <span className="flex flex-col leading-none">
        <span
          className={cn(
            "text-base font-bold tracking-tight",
            isMono
              ? "text-current"
              : "bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] bg-clip-text text-transparent"
          )}
        >
          AlphaLynx <span className="font-medium opacity-90">· 灵犀</span>
        </span>
        {showSlogan ? (
          <span className="mt-1 text-[10px] font-medium tracking-wider text-slate-400">
            See the Alpha. Trade with Discipline.
          </span>
        ) : null}
      </span>
    </span>
  );
}
