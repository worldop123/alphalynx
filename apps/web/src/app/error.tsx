"use client";

import { Button } from "@alphalynx/ui";
import { AlertTriangle, RotateCcw } from "lucide-react";
import type { ReactElement } from "react";

export default function GlobalAppError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): ReactElement {
  return (
    <div className="mx-auto my-16 max-w-md rounded-2xl border border-[#EA3943]/40 bg-[#12141C] p-6 text-xs text-slate-100">
      <div className="flex items-center gap-2 text-base font-bold text-[#EA3943]">
        <AlertTriangle className="h-5 w-5" />
        <span>页面遇到意外错误</span>
      </div>
      <p className="mt-2 text-slate-400">{error.message || "请尝试刷新或返回首页。"}</p>
      <Button variant="primary" size="sm" className="mt-4" onClick={reset}>
        <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
        <span>重试</span>
      </Button>
    </div>
  );
}
