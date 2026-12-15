"use client";

import type { HTMLAttributes, ReactElement, ReactNode } from "react";
import { cn } from "../utils";

export interface CardProps extends HTMLAttributes<HTMLDivElement> {
  interactive?: boolean;
  glow?: "none" | "cyan" | "purple";
  children: ReactNode;
}

/**
 * 玻璃拟态卡片（轻量半透明边框 + 纯 CSS GPU 悬停微动效，避免全页面动画布局抖动）。
 */
export function Card({
  className,
  interactive = false,
  glow = "none",
  children,
  ...props
}: CardProps): ReactElement {
  const glowCls =
    glow === "cyan"
      ? "shadow-[0_0_24px_-10px_rgba(0,229,255,0.3)]"
      : glow === "purple"
        ? "shadow-[0_0_24px_-10px_rgba(124,58,237,0.3)]"
        : "shadow-[0_10px_28px_-16px_rgba(0,0,0,0.55)]";

  return (
    <div
      className={cn(
        "lynx-glass rounded-xl p-4 sm:p-5 transition-[border-color,transform] duration-150",
        interactive && "hover:-translate-y-0.5 hover:border-[#00E5FF]/45",
        glowCls,
        className
      )}
      {...props}
    >
      {children}
    </div>
  );
}

export function CardHeader({
  className,
  ...props
}: HTMLAttributes<HTMLDivElement>): ReactElement {
  return <div className={cn("mb-3 flex items-start justify-between gap-3", className)} {...props} />;
}

export function CardTitle({
  className,
  ...props
}: HTMLAttributes<HTMLHeadingElement>): ReactElement {
  return (
    <h3
      className={cn("text-sm font-semibold tracking-tight text-[var(--lynx-text)]", className)}
      {...props}
    />
  );
}

export function CardDescription({
  className,
  ...props
}: HTMLAttributes<HTMLParagraphElement>): ReactElement {
  return <p className={cn("text-xs text-[var(--lynx-text-muted)]", className)} {...props} />;
}

export function CardContent({
  className,
  ...props
}: HTMLAttributes<HTMLDivElement>): ReactElement {
  return <div className={cn("text-sm", className)} {...props} />;
}
