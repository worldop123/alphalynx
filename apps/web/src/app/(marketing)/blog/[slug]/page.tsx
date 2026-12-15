import { Badge } from "@alphalynx/ui";
import { ArrowLeft } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import type { ReactElement } from "react";
import { compileMdxContent, listMdxCollection, readMdxRaw } from "../../../../lib/marketing/mdx";

export const dynamic = "force-static";

export function generateStaticParams(): Array<{ slug: string }> {
  return listMdxCollection("blog").map((item) => ({ slug: item.slug }));
}

export async function generateMetadata({
  params,
}: {
  params: Promise<{ slug: string }>;
}): Promise<Metadata> {
  const { slug } = await params;
  const entry = readMdxRaw("blog", slug);
  if (!entry) {
    return { title: "文章未找到" };
  }
  return {
    title: entry.meta.title,
    description: entry.meta.description,
  };
}

export default async function BlogDetailPage({
  params,
}: {
  params: Promise<{ slug: string }>;
}): Promise<ReactElement> {
  const { slug } = await params;
  const entry = readMdxRaw("blog", slug);
  if (!entry) {
    notFound();
  }
  const rendered = await compileMdxContent(entry.rawContent);

  return (
    <article className="mx-auto max-w-3xl px-4 py-12 sm:px-6 lg:px-8">
      <Link
        href="/blog"
        className="mb-6 inline-flex items-center gap-1.5 text-xs text-[var(--lynx-text-muted)] hover:text-[#00E5FF]"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
        <span>返回专栏列表</span>
      </Link>

      <header className="border-b border-[var(--lynx-glass-border)] pb-6">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="purple">{entry.meta.category}</Badge>
          <span className="lynx-mono-num text-xs text-[var(--lynx-text-muted)]">
            {entry.meta.date} · {entry.meta.readTime} · {entry.meta.author}
          </span>
        </div>
        <h1 className="mt-3 text-3xl font-black tracking-tight">{entry.meta.title}</h1>
        <p className="mt-2 text-sm text-[var(--lynx-text-muted)]">{entry.meta.description}</p>
      </header>

      <div className="mt-6">{rendered}</div>
    </article>
  );
}
