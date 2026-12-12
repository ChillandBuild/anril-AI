import Link from "next/link";
import ui from "./site.module.css";
import { DEMO_HREF, DEMO_LABEL } from "./content";
import { DataTable } from "./DataTable";
import { DemoSection } from "./DemoSection";
import { Faq } from "./Faq";
import { findPost, postPath } from "./blog-posts";
import { ALL_LANDINGS, READ_MORE, findLanding, type Landing } from "./landing-content";
import { PageIntro } from "./PageIntro";
import { Frame, Kicker } from "./primitives";
import { JsonLd, breadcrumbSchema, faqSchema, productSchema } from "./schema";
import s from "./Landing.module.css";

/** One product page: the answer under the H1, question headings, FAQs, related pages and the demo form. */
export function LandingPage({ page, parent }: { page: Landing; parent?: readonly [name: string, path: string] }) {
  const trail: [string, string][] = parent ? [[parent[0], parent[1]], [page.label, page.path]] : [[page.label, page.path]];
  const related = page.related.map((slug) => findLanding(ALL_LANDINGS, slug)).filter((l): l is Landing => Boolean(l));
  const articles = (READ_MORE[page.slug] ?? []).map((slug) => findPost(slug)).filter((p) => p !== undefined);
  return (
    <Frame>
      <JsonLd data={breadcrumbSchema(trail)} />
      <JsonLd data={faqSchema(page.faqs)} />
      {parent?.[1] === "/product" && page.slug !== "social-media-ads" && <JsonLd data={productSchema(page)} />}
      <PageIntro title={page.h1} lede={page.opening} quickAnswer={page.quickAnswer}>
        <div className={s.cta}>
          <a className={ui.btn} href={DEMO_HREF}>
            {DEMO_LABEL}
          </a>
          <Link prefetch={false} className={ui.tlink} href="/pricing">
            See plans from ₹999 a month
          </Link>
        </div>
      </PageIntro>

      {page.sections.map((sec, i) => (
        <section key={sec.h} className={ui.band} aria-labelledby={`sec-${i}`} data-reveal>
          {i === 0 && <Kicker>{page.kicker}</Kicker>}
          <h2 className={ui.secH} id={`sec-${i}`}>{sec.h}</h2>
          {sec.table && <DataTable {...sec.table} />}
          <div className={s.prose}>
            {sec.p.map((para) => (
              <p key={para.slice(0, 40)}>{para}</p>
            ))}
            {sec.link && (
              <p>
                <Link prefetch={false} className={ui.tlink} href={sec.link.href}>{sec.link.label}</Link>
              </p>
            )}
          </div>
        </section>
      ))}

      <section className={ui.band} id="faq" aria-labelledby="faq-h">
        <Kicker>FAQ</Kicker>
        <h2 className={ui.secH} id="faq-h">Questions about {page.label.toLowerCase()}</h2>
        <Faq items={page.faqs.map((f) => ({ q: f.q, a: f.a }))} />
      </section>

      {articles.length > 0 && (
        <section className={ui.band} aria-labelledby="read-h">
          <h2 className={ui.secH} id="read-h">Read more</h2>
          <ul className={s.related}>
            {articles.map((a) => (
              <li key={a.slug}>
                <Link prefetch={false} href={postPath(a.slug)}>
                  <b>{a.title}</b>
                  <span>{a.description}</span>
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      <section className={ui.band} aria-labelledby="rel-h">
        <h2 className={ui.secH} id="rel-h">Related</h2>
        <ul className={s.related}>
          {related.map((r) => (
            <li key={r.slug}>
              <Link prefetch={false} href={r.path}>
                <b>{r.label}</b>
                <span>{r.opening.split(". ")[0]}.</span>
              </Link>
            </li>
          ))}
          <li>
            <Link prefetch={false} href="/pricing">
              <b>Plans and pricing</b>
              <span>Plans start from ₹999 a month (plus GST).</span>
            </Link>
          </li>
        </ul>
      </section>
      <DemoSection />
    </Frame>
  );
}
