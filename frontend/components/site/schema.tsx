import { CONTACT_EMAIL, MAKER, MAPS_URL, OFFICE, OFFICE_GEO, SITE_URL, SOCIAL, STARTING_PRICE } from "./content";

/** Hidden structured data for Google and AI tools. `data` is built here from the same constants the page shows. */
export function JsonLd({ data }: { data: object }) {
  // "<" is escaped so no string in the data can close the script tag early.
  const json = JSON.stringify(data).replace(/</g, "\u003c");
  return <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: json }} />;
}

export const ORG_ID = `${SITE_URL}/#org`;
export const SOFTWARE_ID = `${SITE_URL}/#software`;

export const ORGANIZATION = {
  "@context": "https://schema.org",
  "@type": ["Organization", "ProfessionalService"],
  "@id": ORG_ID,
  name: "Anril AI",
  alternateName: "Anril",
  url: `${SITE_URL}/`,
  logo: `${SITE_URL}/icons/anril-icon-192.png`,
  image: `${SITE_URL}/og-image.png`,
  priceRange: `From ${STARTING_PRICE} per month`,
  description:
    "AI-powered business growth and commerce platform: WhatsApp campaigns, AI replies, lead scoring, payments and call intelligence.",
  parentOrganization: { "@type": "Organization", name: MAKER.name, url: MAKER.href, taxID: MAKER.gstin },
  telephone: "+91-9047370380",
  email: CONTACT_EMAIL,
  address: {
    "@type": "PostalAddress",
    streetAddress: OFFICE.street,
    addressLocality: OFFICE.city,
    addressRegion: OFFICE.region,
    postalCode: OFFICE.postalCode,
    addressCountry: "IN",
  },
  geo: { "@type": "GeoCoordinates", latitude: OFFICE_GEO.latitude, longitude: OFFICE_GEO.longitude },
  hasMap: MAPS_URL,
  openingHoursSpecification: [
    {
      "@type": "OpeningHoursSpecification",
      dayOfWeek: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
      opens: "10:00",
      closes: "18:00",
    },
  ],
  areaServed: ["IN", "Worldwide"],
  knowsAbout: [
    "WhatsApp AI chatbot",
    "WhatsApp Business API",
    "WhatsApp CRM",
    "Bulk WhatsApp messaging",
    "Lead management",
    "Lead scoring",
    "Telecalling software",
    "Instagram auto reply",
  ],
  contactPoint: {
    "@type": "ContactPoint",
    contactType: "sales",
    telephone: "+91-9047370380",
    email: CONTACT_EMAIL,
    availableLanguage: ["English", "Tamil"],
  },
  sameAs: SOCIAL.map((l) => l.href),
};

export const SOFTWARE = {
  "@context": "https://schema.org",
  "@type": "SoftwareApplication",
  "@id": SOFTWARE_ID,
  name: "Anril AI",
  applicationCategory: "BusinessApplication",
  operatingSystem: "Web browser",
  url: `${SITE_URL}/`,
  publisher: { "@id": ORG_ID },
  description:
    "WhatsApp campaigns (Reach), AI replies and lead scoring (Engage), payments, orders and inventory (Commerce), and Tamil call intelligence (CallIQ) in one connected platform.",
  // Live features only (see llms.txt); nothing that is designed but not shipped.
  featureList: [
    "AI replies on WhatsApp, Instagram, Facebook Messenger and Telegram",
    "Hot, Warm and Cold lead scoring",
    "Shared inbox and WhatsApp CRM with human handover",
    "Bulk WhatsApp campaigns on the official WhatsApp Business API",
    "Razorpay payment links, orders, GST invoices and stock",
    "Telecaller call recording and AI call scoring, including Tamil calls",
  ],
  // No aggregateRating until there are real public reviews.
  offers: {
    "@type": "Offer",
    price: STARTING_PRICE.replace(/[^\d]/g, ""),
    priceCurrency: "INR",
    description: "Starting price per month, plus GST",
    url: `${SITE_URL}/pricing`,
  },
};

/** SoftwareApplication block for one product page, e.g. /whatsapp-chatbot. Same starting offer as SOFTWARE. */
export function productSchema(page: { label: string; description: string; path: string }) {
  return {
    "@context": "https://schema.org",
    "@type": "SoftwareApplication",
    name: `Anril AI ${page.label}`,
    applicationCategory: "BusinessApplication",
    operatingSystem: "Web browser",
    url: `${SITE_URL}${page.path}`,
    description: page.description,
    publisher: { "@id": ORG_ID },
    // A bare @id reference: a typed stub here was read by Google as a second, invalid SoftwareApplication.
    isPartOf: { "@id": SOFTWARE_ID },
    offers: SOFTWARE.offers,
  };
}

export type FaqEntry = { q: string; a: string };

/** The Service block on an industry page, built from the page's own title line and Google description. */
export function serviceSchema(page: { h1: string; description: string; path: string }) {
  return {
    "@context": "https://schema.org",
    "@type": "Service",
    name: page.h1,
    serviceType: "WhatsApp AI agent",
    description: page.description,
    provider: { "@type": "Organization", name: "Anril AI", url: `${SITE_URL}/` },
    areaServed: ["IN", "Tamil Nadu"],
    url: `${SITE_URL}${page.path}`,
    offers: {
      "@type": "Offer",
      priceCurrency: "INR",
      price: STARTING_PRICE.replace(/[^\d]/g, ""),
      description: `Plans from ${STARTING_PRICE} a month plus GST`,
    },
  };
}

export function faqSchema(items: readonly FaqEntry[]) {
  return {
    "@context": "https://schema.org",
    "@type": "FAQPage",
    mainEntity: items.map((i) => ({
      "@type": "Question",
      name: i.q,
      acceptedAnswer: { "@type": "Answer", text: i.a },
    })),
  };
}

/** Home is added first; `trail` is the rest, e.g. [["Pricing", "/pricing"]] or [["Industries", "/industries"], ["Real estate", "/industries/real-estate"]]. */
export function breadcrumbSchema(trail: readonly (readonly [name: string, path: string])[]) {
  const all = [["Home", "/"] as const, ...trail];
  return {
    "@context": "https://schema.org",
    "@type": "BreadcrumbList",
    itemListElement: all.map(([name, path], i) => ({
      "@type": "ListItem",
      position: i + 1,
      name,
      item: `${SITE_URL}${path}`,
    })),
  };
}

