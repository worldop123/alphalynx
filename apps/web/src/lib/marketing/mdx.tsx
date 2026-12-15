import fs from "node:fs";
import path from "node:path";
import { evaluate } from "@mdx-js/mdx";
import matter from "gray-matter";
import type { ComponentType, ReactElement, ReactNode } from "react";
import * as runtime from "react/jsx-runtime";

export interface MdxFrontmatter {
  slug: string;
  title: string;
  description: string;
  category: string;
  date: string;
  readTime: string;
  author: string;
}

export interface MdxEntry {
  meta: MdxFrontmatter;
  rawContent: string;
}

function resolveContentDir(collection: "docs" | "blog"): string {
  const cwd = process.cwd();
  const direct = path.join(cwd, "src", "content", collection);
  if (fs.existsSync(direct)) {
    return direct;
  }
  return path.join(cwd, "apps", "web", "src", "content", collection);
}

export function listMdxCollection(collection: "docs" | "blog"): MdxFrontmatter[] {
  const dir = resolveContentDir(collection);
  if (!fs.existsSync(dir)) {
    return [];
  }
  const files = fs
    .readdirSync(dir)
    .filter((f) => f.endsWith(".mdx"))
    .sort();

  return files.map((file) => {
    const slug = file.replace(/\.mdx$/, "");
    const raw = fs.readFileSync(path.join(dir, file), "utf-8");
    const parsed = matter(raw);
    const data = parsed.data as Partial<MdxFrontmatter>;
    return {
      slug,
      title: data.title ?? slug,
      description: data.description ?? "",
      category: data.category ?? (collection === "docs" ? "开发文档" : "投研专栏"),
      date: data.date ?? "2026-12-01",
      readTime: data.readTime ?? "5 min",
      author: data.author ?? "AlphaLynx Research",
    };
  });
}

export function readMdxRaw(collection: "docs" | "blog", slug: string): MdxEntry | null {
  const safeSlug = slug.replace(/[^a-zA-Z0-9_-]/g, "");
  const filePath = path.join(resolveContentDir(collection), `${safeSlug}.mdx`);
  if (!fs.existsSync(filePath)) {
    return null;
  }
  const raw = fs.readFileSync(filePath, "utf-8");
  const parsed = matter(raw);
  const data = parsed.data as Partial<MdxFrontmatter>;
  return {
    meta: {
      slug: safeSlug,
      title: data.title ?? safeSlug,
      description: data.description ?? "",
      category: data.category ?? (collection === "docs" ? "文档" : "博客"),
      date: data.date ?? "2026-12-01",
      readTime: data.readTime ?? "5 min",
      author: data.author ?? "AlphaLynx Research",
    },
    rawContent: parsed.content,
  };
}

export function scanAllMdxText(): string[] {
  const outputs: string[] = [];
  for (const col of ["docs", "blog"] as const) {
    const dir = resolveContentDir(col);
    if (!fs.existsSync(dir)) {
      continue;
    }
    for (const file of fs.readdirSync(dir)) {
      if (file.endsWith(".mdx")) {
        outputs.push(fs.readFileSync(path.join(dir, file), "utf-8"));
      }
    }
  }
  return outputs;
}

const mdxComponents = {
  h2: ({ children }: { children?: ReactNode }): ReactElement => (
    <h2 className="mt-8 mb-3 text-xl font-bold text-[#00E5FF]">{children}</h2>
  ),
  h3: ({ children }: { children?: ReactNode }): ReactElement => (
    <h3 className="mt-6 mb-2 text-base font-semibold text-slate-100">{children}</h3>
  ),
  p: ({ children }: { children?: ReactNode }): ReactElement => (
    <p className="my-3 text-sm leading-7 text-slate-300">{children}</p>
  ),
  ul: ({ children }: { children?: ReactNode }): ReactElement => (
    <ul className="my-3 list-disc space-y-1.5 pl-5 text-sm text-slate-300">{children}</ul>
  ),
  ol: ({ children }: { children?: ReactNode }): ReactElement => (
    <ol className="my-3 list-decimal space-y-1.5 pl-5 text-sm text-slate-300">{children}</ol>
  ),
  code: ({ children }: { children?: ReactNode }): ReactElement => (
    <code className="lynx-mono-num rounded bg-white/10 px-1.5 py-0.5 text-xs text-[#00E5FF]">
      {children}
    </code>
  ),
  pre: ({ children }: { children?: ReactNode }): ReactElement => (
    <pre className="lynx-mono-num my-4 overflow-x-auto rounded-xl border border-white/10 bg-[#0A0B0F] p-4 text-xs leading-6 text-slate-200">
      {children}
    </pre>
  ),
  blockquote: ({ children }: { children?: ReactNode }): ReactElement => (
    <blockquote className="my-4 rounded-r-xl border-l-2 border-[#00E5FF] bg-[#00E5FF]/5 px-4 py-2 text-sm text-slate-300">
      {children}
    </blockquote>
  ),
  a: ({ href, children }: { href?: string; children?: ReactNode }): ReactElement => {
    const raw = (href ?? "").trim();
    const safeHref = /^(https?:\/\/|\/|#|mailto:)/i.test(raw) ? raw : "#";
    const isExternal = /^https?:\/\//i.test(safeHref);
    return (
      <a
        href={safeHref}
        className="text-[#00E5FF] underline decoration-[#00E5FF]/40 hover:decoration-[#00E5FF]"
        {...(isExternal ? { target: "_blank", rel: "noopener noreferrer" } : {})}
      >
        {children}
      </a>
    );
  },
};

export async function compileMdxContent(source: string): Promise<ReactElement> {
  const mod = await evaluate(source, {
    ...runtime,
    development: false,
  });
  const Content = mod.default as ComponentType<{ components?: typeof mdxComponents }>;
  return <Content components={mdxComponents} />;
}
