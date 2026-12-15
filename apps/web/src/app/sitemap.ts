import type { MetadataRoute } from "next";
import { SITE_URL } from "../lib/marketing/content";
import { listMdxCollection } from "../lib/marketing/mdx";

export default function sitemap(): MetadataRoute.Sitemap {
  const staticRoutes = [
    "",
    "/pricing",
    "/strategies",
    "/security",
    "/about",
    "/docs",
    "/blog",
    "/legal/terms",
    "/legal/privacy",
    "/legal/risk",
    "/status",
  ];

  const docRoutes = listMdxCollection("docs").map((doc) => `/docs/${doc.slug}`);
  const blogRoutes = listMdxCollection("blog").map((post) => `/blog/${post.slug}`);

  return [...staticRoutes, ...docRoutes, ...blogRoutes].map((route) => ({
    url: `${SITE_URL}${route}`,
    lastModified: new Date("2026-12-14T00:00:00.000Z"),
    changeFrequency: route === "" || route === "/status" ? "daily" : "weekly",
    priority: route === "" ? 1 : route === "/pricing" || route === "/strategies" ? 0.9 : 0.7,
  }));
}
