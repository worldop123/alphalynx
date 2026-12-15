"use client";

import {
  createContext,
  useCallback,
  useContext,
  useId,
  useMemo,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import { cn } from "../utils";

interface TabsCtx {
  value: string;
  setValue: (next: string) => void;
  groupId: string;
}

const TabsContext = createContext<TabsCtx | null>(null);

export interface TabsProps {
  defaultValue: string;
  value?: string;
  onValueChange?: (val: string) => void;
  children: ReactNode;
  className?: string;
}

export function Tabs({
  defaultValue,
  value,
  onValueChange,
  children,
  className,
}: TabsProps): ReactElement {
  const [internal, setInternal] = useState(defaultValue);
  const groupId = useId();
  const active = value ?? internal;

  const handleSet = useCallback(
    (next: string): void => {
      setInternal(next);
      onValueChange?.(next);
    },
    [onValueChange]
  );

  const ctxValue = useMemo<TabsCtx>(
    () => ({ value: active, setValue: handleSet, groupId }),
    [active, groupId, handleSet]
  );

  return (
    <TabsContext.Provider value={ctxValue}>
      <div className={cn("w-full", className)}>{children}</div>
    </TabsContext.Provider>
  );
}

export function TabsList({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}): ReactElement {
  return (
    <div
      role="tablist"
      className={cn(
        "lynx-glass inline-flex flex-wrap items-center gap-1 rounded-xl p-1",
        className
      )}
    >
      {children}
    </div>
  );
}

export function TabsTrigger({
  value,
  children,
  className,
}: {
  value: string;
  children: ReactNode;
  className?: string;
}): ReactElement {
  const ctx = useContext(TabsContext);
  const active = ctx !== null && ctx.value === value;

  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={() => ctx?.setValue(value)}
      className={cn(
        "relative rounded-lg px-3 py-1.5 text-xs font-medium transition-colors duration-150",
        active
          ? "text-[var(--lynx-text)]"
          : "text-[var(--lynx-text-muted)] hover:text-[var(--lynx-text)]",
        className
      )}
    >
      {active ? (
        <span className="absolute inset-0 rounded-lg border border-[#00E5FF]/35 bg-gradient-to-r from-[#00E5FF]/15 to-[#7C3AED]/15" />
      ) : null}
      <span className="relative z-10">{children}</span>
    </button>
  );
}

export function TabsContent({
  value,
  children,
  className,
}: {
  value: string;
  children: ReactNode;
  className?: string;
}): ReactElement | null {
  const ctx = useContext(TabsContext);
  if (ctx?.value !== value) {
    return null;
  }
  return (
    <div role="tabpanel" className={cn("mt-3", className)}>
      {children}
    </div>
  );
}
