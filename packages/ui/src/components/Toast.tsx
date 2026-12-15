"use client";

import { AlertCircle, CheckCircle2, Info, X } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import { cn } from "../utils";

export type ToastVariant = "info" | "success" | "warning" | "error";

export interface ToastInput {
  title: string;
  description?: string;
  variant?: ToastVariant;
  durationMs?: number;
}

interface ToastEntry extends ToastInput {
  id: string;
  variant: ToastVariant;
}

interface ToastContextValue {
  toast: (input: ToastInput) => void;
}

const ToastContext = createContext<ToastContextValue>({
  toast: () => undefined,
});

export function LynxToastProvider({ children }: { children: ReactNode }): ReactElement {
  const [items, setItems] = useState<ToastEntry[]>([]);

  const dismiss = useCallback((id: string) => {
    setItems((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const toast = useCallback(
    (input: ToastInput) => {
      const id = `${String(Date.now())}-${Math.random().toString(36).slice(2, 7)}`;
      const entry: ToastEntry = { ...input, id, variant: input.variant ?? "info" };
      setItems((prev) => [...prev.slice(-3), entry]);
      window.setTimeout(() => {
        dismiss(id);
      }, input.durationMs ?? 3800);
    },
    [dismiss]
  );

  const toastCtxValue = useMemo<ToastContextValue>(() => ({ toast }), [toast]);

  return (
    <ToastContext.Provider value={toastCtxValue}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-full max-w-sm flex-col gap-2 px-4 sm:px-0">
        {items.map((item) => {
          const Icon =
            item.variant === "success"
              ? CheckCircle2
              : item.variant === "error" || item.variant === "warning"
                ? AlertCircle
                : Info;
          const borderClr =
            item.variant === "success"
              ? "border-[#16C784]/45"
              : item.variant === "error"
                ? "border-[#EA3943]/45"
                : item.variant === "warning"
                  ? "border-amber-500/45"
                  : "border-[#00E5FF]/40";
          const iconClr =
            item.variant === "success"
              ? "text-[#16C784]"
              : item.variant === "error"
                ? "text-[#EA3943]"
                : item.variant === "warning"
                  ? "text-amber-400"
                  : "text-[#00E5FF]";

          return (
            <div
              key={item.id}
              data-testid="lynx-toast-item"
              className={cn(
                "lynx-glass pointer-events-auto flex items-start gap-2.5 rounded-xl p-3.5 shadow-xl",
                borderClr
              )}
            >
              <Icon className={cn("mt-0.5 h-4 w-4 shrink-0", iconClr)} />
              <div className="min-w-0 flex-1">
                <div className="text-xs font-semibold text-[var(--lynx-text)]">{item.title}</div>
                {item.description ? (
                  <div className="mt-0.5 text-[11px] text-[var(--lynx-text-muted)]">
                    {item.description}
                  </div>
                ) : null}
              </div>
              <button
                type="button"
                onClick={() => {
                  dismiss(item.id);
                }}
                className="rounded p-0.5 text-[var(--lynx-text-muted)] hover:bg-white/10"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useLynxToast(): ToastContextValue {
  return useContext(ToastContext);
}
