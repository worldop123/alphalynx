"use client";

import { cva, type VariantProps } from "class-variance-authority";
import { Loader2 } from "lucide-react";
import type { ButtonHTMLAttributes, ReactElement } from "react";
import { cn } from "../utils";

export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 rounded-lg font-medium transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#00E5FF]/60 disabled:pointer-events-none disabled:opacity-50 active:scale-[0.98] motion-reduce:active:scale-100 select-none",
  {
    variants: {
      variant: {
        primary:
          "bg-gradient-to-r from-[#00E5FF] to-[#7C3AED] text-slate-950 font-semibold shadow-[0_0_24px_-6px_rgba(0,229,255,0.45)] hover:brightness-110",
        secondary:
          "lynx-glass text-[var(--lynx-text)] hover:border-[#00E5FF]/50 hover:bg-white/10",
        outline:
          "border border-[var(--lynx-border-strong)] bg-transparent text-[var(--lynx-text)] hover:border-[#00E5FF]/60 hover:bg-[#00E5FF]/5",
        ghost: "bg-transparent text-[var(--lynx-text-muted)] hover:bg-white/5 hover:text-[var(--lynx-text)]",
        profit:
          "bg-[#16C784] text-slate-950 font-semibold hover:bg-[#16C784]/90 shadow-[0_0_20px_-6px_rgba(22,199,132,0.45)]",
        danger:
          "bg-[#EA3943] text-white font-semibold hover:bg-[#EA3943]/90 shadow-[0_0_20px_-6px_rgba(234,57,67,0.45)]",
      },
      size: {
        sm: "h-8 px-3 text-xs",
        md: "h-9 px-4 text-sm",
        lg: "h-11 px-5 text-sm",
        icon: "h-9 w-9 p-0",
      },
    },
    defaultVariants: {
      variant: "primary",
      size: "md",
    },
  }
);

export interface ButtonProps
  extends ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  loading?: boolean;
}

/**
 * 定制金融级按钮（支持电光青紫渐变主按钮、盈利绿/亏损红快捷按钮及加载态）。
 */
export function Button({
  className,
  variant,
  size,
  loading = false,
  disabled,
  children,
  ...props
}: ButtonProps): ReactElement {
  return (
    <button
      className={cn(buttonVariants({ variant, size }), className)}
      disabled={disabled || loading}
      {...props}
    >
      {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : null}
      {children}
    </button>
  );
}
