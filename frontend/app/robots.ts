import type { MetadataRoute } from "next";

const SITE_URL = "https://www.anrilaitech.com";

// The app itself (dashboard, admin and developer consoles, auth callbacks) is never useful in search.
const PRIVATE = ["/dashboard", "/operator", "/developer", "/auth", "/offline"];

// Search and AI assistants we want to read the public site, named so nobody has to guess that "*" covers them.
// Google-Extended and Applebot-Extended only control AI use; they never crawl on their own.
const NAMED_BOTS = [
  "Googlebot",
  "Bingbot",
  "GPTBot",
  "OAI-SearchBot",
  "ChatGPT-User",
  "ClaudeBot",
  "Claude-SearchBot",
  "Claude-User",
  "PerplexityBot",
  "Perplexity-User",
  "Google-Extended",
  "Applebot",
  "Applebot-Extended",
  "DuckAssistBot",
  "meta-externalagent",
];

export default function robots(): MetadataRoute.Robots {
  return {
    rules: [
      { userAgent: NAMED_BOTS, allow: "/", disallow: PRIVATE },
      { userAgent: "*", allow: "/", disallow: PRIVATE },
    ],
    sitemap: `${SITE_URL}/sitemap.xml`,
    host: SITE_URL,
  };
}
