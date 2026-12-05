#!/usr/bin/env node
// Tells Bing, Yandex and other IndexNow search engines that public pages changed.
// Run after a marketing-site deploy:  node scripts/indexnow-ping.mjs            (every URL in the live sitemap)
//                                     node scripts/indexnow-ping.mjs /pricing /blog/new-post   (just these)
// The key is the name of the 32-character .txt file in frontend/public (it must stay deployed, or the ping is ignored).
import { readdirSync } from "node:fs";

const HOST = "www.anrilaitech.com";
const SITE = `https://${HOST}`;
const publicDir = new URL("../frontend/public/", import.meta.url);
const keyFile = readdirSync(publicDir).find((f) => /^[0-9a-f]{32}\.txt$/.test(f));
if (!keyFile) throw new Error("No IndexNow key file in frontend/public");
const KEY = keyFile.slice(0, -4);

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
