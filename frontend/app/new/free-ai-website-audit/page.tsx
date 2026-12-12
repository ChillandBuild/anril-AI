import type { Metadata } from "next";
import ui from "@/components/site/site.module.css";
import demo from "@/components/site/Demo.module.css";
import s from "@/components/site/Landing.module.css";
import { AuditForm } from "@/components/site/AuditForm";
import { AUDIT_PATH } from "@/components/site/audit-request";
import { DemoSection } from "@/components/site/DemoSection";
import { Faq } from "@/components/site/Faq";
import { AUDIT_FAQ } from "@/components/site/faqs";
import { PageIntro } from "@/components/site/PageIntro";
import { Frame, Kicker } from "@/components/site/primitives";
import { JsonLd, breadcrumbSchema, faqSchema } from "@/components/site/schema";

export const metadata: Metadata = {
  title: { absolute: "Free AI Website Audit: Google and AI Search | Anril AI" },
  description:
    "Ask for a free audit of your business website. See how you appear on Google and in AI search like ChatGPT and Gemini, and what to improve. Sent on WhatsApp.",
  alternates: { canonical: AUDIT_PATH },
};

const CHECKS: readonly (readonly [string, string])[] = [
  ["Google", "whether your pages come up when customers search for what you sell."],
  ["AI search", "whether tools like ChatGPT, Gemini and Perplexity can read your website and mention your business."],
  ["Enquiries", "how easily a visitor can ask a question and get an answer."],
];

export default function AuditPage() {
  return (
    <Frame>
      <JsonLd data={faqSchema(AUDIT_FAQ)} />
      <JsonLd data={breadcrumbSchema([["Free AI website audit", AUDIT_PATH]])} />
      <PageIntro
        title="Free AI website audit"
        lede="Customers now ask Google and AI tools before they choose a business. Tell us your website and we will check how you appear in both, and what to improve. It is free, and we send it on WhatsApp."
      />
      <section className={demo.close} id="audit" aria-labelledby="audit-h">
        <div className={demo.t} data-reveal>
          <div className={demo.rule} />
          <h2 id="audit-h">What we check</h2>
          <div className={s.prose}>
            <ul>
              {CHECKS.map(([name, text]) => (
                <li key={name}><b>{name}:</b> {text}</li>
              ))}
            </ul>
          </div>
        </div>
        <AuditForm />
      </section>
      <section className={ui.band} id="faq" aria-labelledby="faq-h">
        <Kicker>FAQ</Kicker>
        <h2 className={ui.secH} id="faq-h">Questions about the audit</h2>
        <Faq items={AUDIT_FAQ.map((f) => ({ q: f.q, a: f.a }))} />
      </section>
      <DemoSection />
    </Frame>
  );
}
