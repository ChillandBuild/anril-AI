import type { Metadata } from "next";
import ui from "@/components/site/site.module.css";
import { ChannelFlow } from "@/components/site/ChannelFlow";
import { DemoSection } from "@/components/site/DemoSection";
import { FeatureRow } from "@/components/site/FeatureRow";
import { FEATURES } from "@/components/site/features";
import { ProductIntro } from "@/components/site/ProductIntro";
import { BeforeAfter } from "@/components/site/BeforeAfter";
import { Frame, Kicker } from "@/components/site/primitives";
import { JsonLd, breadcrumbSchema } from "@/components/site/schema";

export const metadata: Metadata = {
  title: { absolute: "Bulk WhatsApp, AI Chat Agent & CRM | Anril AI" },
  description:
    "Bulk WhatsApp sender, AI chat agent that replies in your customer's language, lead management with Hot/Warm/Cold scoring, payment links and telecaller call tracking in one platform.",
  alternates: { canonical: "/product" },
};

export default function ProductPage() {
  return (
    <Frame>
      <JsonLd data={breadcrumbSchema([["Products", "/product"]])} />
      <ProductIntro />
      <p className={ui.swipeHint} aria-hidden="true">Swipe sideways to see all four steps →</p>
      <div className={ui.swipe} role="region" aria-label="Product features, four steps" tabIndex={0}>
        {FEATURES.map((f, i) => (
          <FeatureRow key={f.id} feature={f} flip={i % 2 === 1} showPoints linkHref="#demo" linkLabel="See it in a demo" />
        ))}
      </div>
      <BeforeAfter />
      <section className={ui.band} id="channels" aria-labelledby="ch-h">
        <Kicker>Channels</Kicker>
        <h2 className={ui.secH} id="ch-h">Every channel, one list of leads</h2>
        <p className={ui.lede}>
          Enquiries from WhatsApp, Instagram, Facebook Messenger, Telegram, web chat and phone arrive in the same place and
          leave sorted, with the hot ones at the top.
        </p>
        <ChannelFlow />
      </section>
      <DemoSection />
    </Frame>
  );
}
