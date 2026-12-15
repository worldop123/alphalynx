"use client";

import { DesignShowcase } from "@alphalynx/ui";
import type { ReactElement } from "react";
import { useAdminLocale } from "../../components/Providers";

/**
 * AlphaLynx 管理后台 /design 组件规范预览页面。
 */
export default function AdminDesignPage(): ReactElement {
  const { locale, setLocale } = useAdminLocale();

  return <DesignShowcase locale={locale} onLocaleChange={setLocale} />;
}
