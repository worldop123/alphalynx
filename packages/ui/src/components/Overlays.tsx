"use client";

import { AlertOctagon, X } from "lucide-react";
import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { useLynxUiTranslation } from "../i18n";
import { cn } from "../utils";
import { Button } from "./Button";

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  className?: string;
}

/**
 * 居中模态框 Dialog。
 */
export function Dialog({
  open,
  onClose,
  title,
  description,
  children,
  className,
}: DialogProps): ReactElement | null {
  useEffect(() => {
    if (!open) {
      return undefined;
    }
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === "Escape") {
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [onClose, open]);

  if (!open) {
    return null;
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      className="fixed inset-0 z-50 flex items-end justify-center bg-black/65 p-0 backdrop-blur-sm sm:items-center sm:p-4"
      onClick={onClose}
    >
      <div
        className={cn(
          "lynx-glass max-h-[88dvh] w-full overflow-y-auto rounded-t-3xl p-5 pb-[max(1.25rem,env(safe-area-inset-bottom))] shadow-2xl sm:max-w-md sm:rounded-2xl sm:pb-5",
          className
        )}
        onClick={(e) => {
          e.stopPropagation();
        }}
      >
        <div className="mx-auto mb-3 h-1 w-10 rounded-full bg-white/20 sm:hidden" />
        <div className="mb-3 flex items-start justify-between gap-3">
          <div>
            <h3 className="text-base font-semibold text-[var(--lynx-text)]">{title}</h3>
            {description ? (
              <p className="mt-1 text-xs text-[var(--lynx-text-muted)]">{description}</p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg text-[var(--lynx-text-muted)] hover:bg-white/10 sm:min-h-0 sm:min-w-0 sm:p-1"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

export interface ConfirmDangerDialogProps {
  open: boolean;
  onClose: () => void;
  onConfirm: () => void;
  title: string;
  description: string;
  confirmPhrase: string;
  consequences?: string[];
  loading?: boolean;
  children?: ReactNode;
}

/**
 * 危险操作二次确认框（具体告知影响数字与后果，并要求输入精确确认文字）。
 */
export function ConfirmDangerDialog({
  open,
  onClose,
  onConfirm,
  title,
  description,
  confirmPhrase,
  consequences,
  loading = false,
  children,
}: ConfirmDangerDialogProps): ReactElement | null {
  const { t } = useLynxUiTranslation();
  const [typed, setTyped] = useState("");

  useEffect(() => {
    if (!open) {
      setTyped("");
    }
  }, [open]);

  const matched = typed.trim() === confirmPhrase;

  return (
    <Dialog open={open} onClose={onClose} title={title} description={description}>
      <div className="space-y-4">
        {consequences && consequences.length > 0 ? (
          <div className="rounded-xl border border-amber-400/35 bg-amber-400/10 p-3 text-xs text-[var(--lynx-text)]">
            <div className="mb-1 font-semibold text-amber-400">执行后将发生以下影响：</div>
            <ul className="space-y-1 text-[var(--lynx-text-muted)]">
              {consequences.map((item) => (
                <li key={item}>• {item}</li>
              ))}
            </ul>
          </div>
        ) : null}
        {children}
        <div className="flex items-start gap-2.5 rounded-xl border border-[#EA3943]/40 bg-[#EA3943]/10 p-3 text-xs text-[#EA3943]">
          <AlertOctagon className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{t("confirmDangerPlaceholder", { phrase: confirmPhrase })}</span>
        </div>

        <input
          type="text"
          value={typed}
          onChange={(e) => {
            setTyped(e.target.value);
          }}
          data-testid="confirm-danger-input"
          placeholder={confirmPhrase}
          className="lynx-mono-num w-full rounded-lg border border-[var(--lynx-glass-border)] bg-black/25 px-3 py-2 text-sm text-[var(--lynx-text)] focus:border-[#EA3943] focus:outline-none"
        />

        <div className="flex justify-end gap-2">
          <Button variant="secondary" size="sm" onClick={onClose}>
            {t("cancel")}
          </Button>
          <Button
            variant="danger"
            size="sm"
            loading={loading}
            disabled={!matched}
            data-testid="confirm-danger-submit"
            onClick={() => {
              if (matched) {
                onConfirm();
              }
            }}
          >
            {t("confirmDangerBtn")}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export interface DrawerProps {
  open: boolean;
  onClose: () => void;
  title: string;
  side?: "right" | "left";
  children: ReactNode;
}

/**
 * 响应式侧滑抽屉 Drawer（移动端自适应全宽）。
 */
export function Drawer({
  open,
  onClose,
  title,
  side = "right",
  children,
}: DrawerProps): ReactElement | null {
  if (!open) {
    return null;
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      className="fixed inset-0 z-50 flex bg-black/60 backdrop-blur-sm"
      onClick={onClose}
    >
      <div
        onClick={(e) => {
          e.stopPropagation();
        }}
        className={cn(
          "lynx-glass flex h-full w-full max-w-md flex-col p-5 shadow-2xl",
          side === "right" ? "ml-auto border-l" : "mr-auto border-r"
        )}
      >
        <div className="mb-4 flex items-center justify-between border-b border-[var(--lynx-glass-border)] pb-3">
          <h3 className="text-sm font-semibold text-[var(--lynx-text)]">{title}</h3>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-[var(--lynx-text-muted)] hover:bg-white/10"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto">{children}</div>
      </div>
    </div>
  );
}
