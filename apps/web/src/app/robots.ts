import type { MetadataRoute } from "next";
import { SITE_URL } from "../lib/marketing/content";

export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      {
        userAgent: "*",
        allow: ["/", "/pricing", "/strategies", "/security", "/about", "/docs", "/blog", "/legal/", "/status"],
        disallow: ["/api/", "/dashboard", "/radar", "/lab", "/council", "/hub", "/settings"],
      },
    ],
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
