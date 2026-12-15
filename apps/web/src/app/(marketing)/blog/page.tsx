import { Badge } from "@alphalynx/ui";
import { ArrowRight, FileText } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import type { ReactElement } from "react";
import { listMdxCollection } from "../../../lib/marketing/mdx";

export const dynamic = "force-static";

export const metadata: Metadata = {
  title: "量化研究博客",
  description: "AlphaLynx · 灵犀 工程架构实践、AI 风控协同与实时量化基础设施深度专栏。",
};

export default function BlogIndexPage(): ReactElement {
  const posts = listMdxCollection("blog");

  return (
    <div className="mx-auto max-w-5xl px-4 py-14 sm:px-6 lg:px-8">
      <div className="mb-10">
        <Badge variant="purple">Engineering & Research Blog</Badge>
        <h1 className="mt-3 text-3xl font-black tracking-tight sm:text-4xl">
          AlphaLynx 技术与量化专栏
        </h1>
        <p className="mt-2 text-sm text-[var(--lynx-text-muted)]">
          深入探讨全链路实时行情推送、硬编码风控工程实践与多专家 AI 协同架构。
        </p>
      </div>

      <div className="space-y-4">
        {posts.map((post) => (
          <Link
            key={post.slug}
            href={`/blog/${post.slug}`}
            className="lynx-glass group block rounded-2xl p-6 transition-colors hover:border-[#00E5FF]/60"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Badge variant="cyan">{post.category}</Badge>
                <span className="lynx-mono-num text-xs text-[var(--lynx-text-muted)]">
                  {post.date} · {post.readTime}
                </span>
              </div>
              <span className="text-xs text-[var(--lynx-text-muted)]">{post.author}</span>
            </div>
            <h2 className="mt-3 flex items-center gap-2 text-lg font-bold group-hover:text-[#00E5FF]">
              <FileText className="h-4 w-4 shrink-0 text-[#7C3AED]" />
              <span>{post.title}</span>
            </h2>
            <p className="mt-2 text-xs leading-relaxed text-[var(--lynx-text-muted)]">
              {post.description}
            </p>
            <div className="mt-4 inline-flex items-center gap-1 text-xs font-semibold text-[#00E5FF]">
              <span>阅读文章</span>
              <ArrowRight className="h-3.5 w-3.5 transition-transform group-hover:translate-x-0.5" />
            </div>
          </Link>
        ))}
      </div>
    </div>
  );
}
