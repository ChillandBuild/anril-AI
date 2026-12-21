/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  reactStrictMode: true,
  compress: true,
  poweredByHeader: false,
  eslint: {
    ignoreDuringBuilds: true,
  },
  experimental: {
    optimizePackageImports: ["lucide-react"],
  },
  images: {
    formats: ["image/avif", "image/webp"],
  },
  // The marketing site lives in app/new but is served at clean addresses: "/", "/product", "/pricing",
  // "/industries" and "/about" rewrite to it in place (the address bar stays clean). Any old /new address
  // redirects to the clean one; the #hash is kept by the browser. app/page.tsx is no longer reached.
  // The Operator Console (the Claude Access consent screen above all) must never be shown inside
  // another site's frame: a hidden frame could trick an admin into clicking Allow. Same for the Developer console.
  async headers() {
    const noFrame = [
      { key: "Content-Security-Policy", value: "frame-ancestors 'none'" },
      { key: "X-Frame-Options", value: "DENY" },
    ];
    return [
      ...["/operator/:path*", "/developer/:path*"].map((source) => ({ source, headers: noFrame })),
      {
        // Staff open these from WhatsApp: the address is their key, so it must not reach other sites or search engines.
        source: "/attendance/:path*",
        headers: [
          ...noFrame,
          { key: "Referrer-Policy", value: "no-referrer" },
          { key: "Permissions-Policy", value: "camera=(self), geolocation=(self)" },
          { key: "X-Robots-Tag", value: "noindex, nofollow" },
        ],
      },
    ];
  },
  async redirects() {
    return [
      { source: "/operator/scheduler", destination: "/developer/schedulers", permanent: false },
      { source: "/new", destination: "/", permanent: true },
      { source: "/new/:path*", destination: "/:path*", permanent: true },
    ];
  },
  async rewrites() {
    return {
      beforeFiles: [
        { source: "/", destination: "/new" },
        { source: "/product", destination: "/new/product" },
        { source: "/pricing", destination: "/new/pricing" },
        { source: "/industries", destination: "/new/industries" },
        { source: "/about", destination: "/new/about" },
        { source: "/industries/:slug", destination: "/new/industries/:slug" },
        { source: "/blog", destination: "/new/blog" },
        { source: "/blog/:slug", destination: "/new/blog/:slug" },
        { source: "/website-development", destination: "/new/website-development" },
        { source: "/free-ai-website-audit", destination: "/new/free-ai-website-audit" },
        // The six product pages and three "alternative" pages (app/new/[slug]); keep in step with ALL_LANDINGS in landing-content.ts.
        ...["whatsapp-chatbot", "bulk-whatsapp-sender", "whatsapp-crm", "telecaller-software", "whatsapp-payments", "social-media-ads", "wati-alternative", "interakt-alternative", "aisensy-alternative"].map(
          (slug) => ({ source: `/${slug}`, destination: `/new/${slug}` }),
        ),
      ],
      afterFiles: [],
      fallback: [],
    };
  },
};

export default nextConfig;
