import { Badge } from "@alphalynx/ui";
import { ArrowRight, BookOpen } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactElement } from "react";
import { listMdxCollection } from "../../../lib/marketing/mdx";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "MDX 文档中心",
  description: "AlphaLynx · 灵犀 官方使用指南、API Key 安全规范、机会雷达与风控白皮书。",
};

export default function DocsIndexPage(): ReactElement {
  const docs = listMdxCollection("docs");

  return (
    <div className="mx-auto max-w-5xl px-4 py-14 sm:px-6 lg:px-8">
      <div className="mb-10">
        <Badge variant="cyan">MDX Documentation</Badge>
        <h1 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">
          AlphaLynx 文档中心
        </h1>
        <p className="mt-2 text-sm text-[var(--lynx-text-muted)]">
          从 5 分钟快速接入官方模拟盘，到深入了解信封加密、L1/L2 机会雷达与 6 层风控责任链。
        </p>
      </div>

      <div className="grid gap-4 md:grid-cols-2">
        {docs.map((doc) => (
          <Link
            key={doc.slug}
            href={`/docs/${doc.slug}`}
            className="lynx-glass group flex flex-col justify-between rounded-2xl p-5 transition-colors hover:border-[#00E5FF]/60"
          >
            <div>
              <div className="flex items-center justify-between gap-2">
                <Badge variant="purple">{doc.category}</Badge>
                <span className="lynx-mono-num text-[11px] text-[var(--lynx-text-muted)]">
                  {doc.readTime}
                </span>
              </div>
              <h2 className="mt-3 flex items-center gap-2 text-base font-bold group-hover:text-[#00E5FF]">
                <BookOpen className="h-4 w-4 shrink-0 text-[#00E5FF]" />
                <span>{doc.title}</span>
              </h2>
              <p className="mt-2 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
                {doc.description}
              </p>
            </div>
            <div className="mt-4 flex items-center gap-1 text-xs font-semibold text-[#00E5FF]">
              <span>阅读全文</span>
              <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
            </div>
          </Link>
        ))}
      </div>
    </div>
  );
}
