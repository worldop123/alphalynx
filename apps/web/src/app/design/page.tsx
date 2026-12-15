"use client";

import { DesignShowcase } from "@alphalynx/ui";
import type { ReactElement } from "react";
import { useAppStore } from "../../store/useAppStore";

/**
 * AlphaLynx 用户端 /design 组件规范预览页面。
 */
export default function WebDesignPage(): ReactElement {
  const locale = useAppStore((s) => s.locale);
  const setLocale = useAppStore((s) => s.setLocale);

  return <DesignShowcase locale={locale} onLocaleChange={setLocale} />;
}
