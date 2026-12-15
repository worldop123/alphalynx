import { cva, type VariantProps } from "class-variance-authority";
import type { HTMLAttributes, ReactElement } from "react";
import { cn } from "../utils";

export const badgeVariants = cva(
  "inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium tracking-wide",
  {
    variants: {
      variant: {
        default: "border-[var(--lynx-glass-border)] bg-white/5 text-[var(--lynx-text-muted)]",
        cyan: "border-[#00E5FF]/40 bg-[#00E5FF]/10 text-[#00E5FF]",
        purple: "border-[#7C3AED]/40 bg-[#7C3AED]/15 text-purple-300",
        profit: "border-[#16C784]/40 bg-[#16C784]/12 text-[#16C784]",
        loss: "border-[#EA3943]/40 bg-[#EA3943]/12 text-[#EA3943]",
        warning: "border-amber-500/40 bg-amber-500/12 text-amber-400",
        info: "border-sky-400/40 bg-sky-400/12 text-sky-400",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
);

export interface BadgeProps
  extends HTMLAttributes<HTMLSpanElement>,
    VariantProps<typeof badgeVariants> {}

export function Badge({ className, variant, ...props }: BadgeProps): ReactElement {
  return <span className={cn(badgeVariants({ variant }), className)} {...props} />;
}
