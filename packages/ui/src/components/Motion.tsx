"use client";

import { motion, useReducedMotion } from "framer-motion";
import type { ReactElement, ReactNode } from "react";
import { cn } from "../utils";

/**
 * 页面级渐入容器（严格遵守 prefers-reduced-motion）。
 */
export function PageTransition({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}): ReactElement {
  const reduced = useReducedMotion();
  if (reduced) {
    return <div className={className}>{children}</div>;
  }
  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.24, ease: "easeOut" }}
      className={cn(className)}
    >
      {children}
    </motion.div>
  );
}
