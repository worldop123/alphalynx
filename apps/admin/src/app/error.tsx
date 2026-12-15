"use client";

import { Button } from "@alphalynx/ui";
import { AlertTriangle, RotateCcw } from "lucide-react";
import type { ReactElement } from "react";

export default function AdminErrorBoundary({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): ReactElement {
  return (
    <div className="mx-auto my-12 max-w-lg rounded-2xl border border-[#EA3943]/40 bg-[#12141C] p-6 text-xs">
      <div className="flex items-center gap-2 text-base font-bold text-[#EA3943]">
        <AlertTriangle className="h-5 w-5" />
        <span>管理控制台视图异常</span>
      </div>
      <p className="mt-2 text-slate-300">{error.message || "请检查认证会话或网络后重试。"}</p>
      <Button variant="primary" size="sm" className="mt-4" onClick={reset}>
        <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
        <span>重试渲染</span>
      </Button>
    </div>
  );
}
