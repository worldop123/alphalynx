"use client";

import { Button } from "@alphalynx/ui";
import { AlertTriangle, RotateCcw } from "lucide-react";
import { useEffect, type ReactElement } from "react";

export default function AppConsoleError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}): ReactElement {
  useEffect(() => {
    console.error("[AlphaLynx Console ErrorBoundary]", error.message);
  }, [error]);

  return (
    <div className="mx-auto my-12 max-w-lg rounded-2xl border border-[#EA3943]/40 bg-[#12141C] p-6 text-xs">
      <div className="flex items-center gap-2 text-base font-bold text-[#EA3943]">
        <AlertTriangle className="h-5 w-5" />
        <span>控制台模块渲染异常</span>
      </div>
      <p className="mt-2 leading-relaxed text-slate-300">
        {error.message || "页面加载或实时状态解析失败，请点击下方按钮重试。"}
      </p>
      <Button variant="primary" size="sm" className="mt-4" onClick={reset}>
        <RotateCcw className="mr-1.5 h-3.5 w-3.5" />
        <span>重新加载当前模块</span>
      </Button>
    </div>
  );
}
