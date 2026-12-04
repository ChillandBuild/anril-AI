#!/usr/bin/env node
// Tells Bing, Yandex and other IndexNow search engines that public pages changed.
// Run after a marketing-site deploy:  node scripts/indexnow-ping.mjs            (every URL in the live sitemap)
//                                     node scripts/indexnow-ping.mjs /pricing /blog/new-post   (just these)
// The key file lives at frontend/public/<key>.txt and must stay deployed, or the ping is ignored.
const HOST = "www.anrilaitech.com";
const KEY = "4f4fc248690665cf549458cd7168b02e";
const SITE = `https://${HOST}`;

async function sitemapUrls() {
  const xml = await (await fetch(`${SITE}/sitemap.xml`)).text();
  return [...xml.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]);
}

const args = process.argv.slice(2);
const urlList = args.length ? args.map((p) => (p.startsWith("http") ? p : `${SITE}${p}`)) : await sitemapUrls();

const res = await fetch("https://api.indexnow.org/indexnow", {
  method: "POST",
  headers: { "Content-Type": "application/json; charset=utf-8" },
  body: JSON.stringify({ host: HOST, key: KEY, keyLocation: `${SITE}/${KEY}.txt`, urlList }),
});
console.log(`IndexNow: ${res.status} ${res.statusText} for ${urlList.length} URL(s)`);
// 200/202 = accepted. 403 = key file not reachable yet (deploy first). 422 = a URL is not on this host.
process.exit(res.ok ? 0 : 1);
