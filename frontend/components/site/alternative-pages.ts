import type { Landing } from "./landing-content";
import type { FaqEntry } from "./schema";

// "[Competitor] alternative" pages. Competitor facts come only from each vendor's own India pricing page,
// read 5 Dec 2026 (the same check as the comparison article). Re-check before changing any number (decision D6).
// Rules: we make Anril, say so; no negative claims about the other tool; where we could not verify something, we don't say it.
// Anril's public price is only "from ₹999 a month"; per-plan prices are shared on a call.

const CHECKED = "Prices checked on 5 December 2026 on the vendor's India pricing page. Meta's WhatsApp message charges apply separately on every tool.";

const ANRIL_ONE_PLATFORM =
  "Anril puts AI replies, a CRM with Hot, Warm and Cold lead scoring, bulk WhatsApp campaigns, payment links and orders, and telecaller call tracking in one platform, so an enquiry is followed from the first message to the sale.";

type Tool = "Wati" | "Interakt" | "AiSensy";

/** Row, then each tool's fact, then Anril's. Same facts as the comparison article's table in blog-posts.ts. */
const FACTS: readonly ({ row: string; Anril: string } & Record<Tool, string>)[] = [
  {
    row: "Starting price a month", Anril: "From ₹999 + GST",
    Wati: "Growth ₹2,999 (₹2,699 billed quarterly)", Interakt: "Growth ₹2,799 + tax", AiSensy: "Free plan; Basic ₹1,500, Pro ₹3,200",
  },
  {
    row: "AI replies", Anril: "Included",
    Wati: "2,000 AI credits a month on Growth", Interakt: "WhatsApp AI Agents add-on, listed at ₹3,000", AiSensy: "AI Agent add-on, ₹1,350 a month for 1,000 AI messages",
  },
  { row: "Bulk WhatsApp campaigns", Anril: "Yes", Wati: "Yes", Interakt: "Yes, on WhatsApp plans", AiSensy: "Paid plans only" },
  { row: "Try before you buy", Anril: "Free demo, no free trial", Wati: "7-day free trial", Interakt: "Free trial", AiSensy: "Free Forever plan (no broadcasts)" },
];

function sideBySide(tool: Tool): Landing["sections"][number] {
  return {
    h: `${tool} and Anril side by side`,
    table: { head: ["", tool, "Anril"], rows: FACTS.map((f) => [f.row, f[tool], f.Anril]) },
    p: ["Prices checked on 5 December 2026 on each vendor's India pricing page. Meta's WhatsApp message charges are extra on every tool."],
    link: { href: "/blog/wati-vs-interakt-vs-aisensy-vs-anril", label: "See the full comparison: Wati vs Interakt vs AiSensy vs Anril" },
  };
}

function bestAlternative(tool: Tool): FaqEntry {
  return {
    q: `Which is the best ${tool} alternative in India?`,
    a: "It depends on what you need. AiSensy has a free plan to start, Interakt is built for selling from a WhatsApp catalogue, and Anril answers every enquiry with AI, scores leads Hot, Warm or Cold and tracks telecaller calls. Our comparison article shows all four side by side.",
  };
}

const REPLIES_IN_TAMIL: FaqEntry = {
  q: "Does Anril reply in Tamil?",
  a: "Yes. It replies in each customer's own language, including Tamil, Tanglish and English, and understands voice notes.",
};
const KEEP_NUMBER: FaqEntry = {
  q: "Can I keep my WhatsApp number if I move to Anril?",
  a: "Yes. Your existing number can be connected to Anril. We set it up with you.",
};

export const ALTERNATIVE_PAGES: readonly Landing[] = [
  {
    slug: "wati-alternative",
    path: "/wati-alternative",
    kicker: "Compare",
    label: "Wati alternative",
    title: "Wati Alternative in India (2026): Price and Features Compared | Anril AI",
    description:
      "Wati Growth costs ₹2,999/month. Anril AI, a WhatsApp AI agent with AI replies, lead scoring, payments and call tracking, starts from ₹999/month.",
    h1: "Wati alternative: Anril AI",
    quickAnswer: true,
    opening:
      "Anril AI is a WhatsApp AI agent and CRM from Coimbatore, and an alternative to Wati. Wati Growth costs ₹2,999 a month (₹2,699 billed quarterly) and includes 2,000 AI credits. Anril starts from ₹999 a month plus GST with AI replies included, and adds Hot, Warm and Cold lead scoring, payment links and telecaller call tracking.",
    sections: [
      {
        h: "What Wati offers",
        p: [
          "Wati is a well-known WhatsApp tool with a team inbox, a bot builder and broadcasts. Its Growth plan is ₹2,999 a month, or ₹2,699 a month billed quarterly, and includes 2,000 AI credits a month. Instagram and Facebook messages come in on the Growth plan. Wati offers a 7-day free trial.",
          CHECKED,
        ],
      },
      {
        h: "What Anril adds",
        p: [
          ANRIL_ONE_PLATFORM,
          "The AI replies in each customer's own language, including Tamil, Tanglish and English, and understands voice notes. Hot leads are handed to your team with the whole chat, and telecallers' calls are recorded and scored, including calls in Tamil.",
        ],
      },
      sideBySide("Wati"),
      {
        h: "Who should stay with Wati, and who should look at Anril",
        p: [
          "If your team is happy building its own bot flows and mainly needs a shared inbox and broadcasts, Wati is a mature choice. If you want enquiries answered by AI, sorted by how ready they are to buy, and followed up by phone and payment link from one dashboard, book a free Anril demo and compare it on your own enquiries.",
        ],
      },
    ],
    faqs: [
      bestAlternative("Wati"),
      { q: "Is Anril an alternative to Wati?", a: "Yes. Anril sends bulk WhatsApp campaigns and replies with AI like Wati, and also adds Hot, Warm and Cold lead scoring, payment links and orders, and telecaller call tracking in the same platform." },
      { q: "How much does Anril cost compared with Wati?", a: "Anril plans start from ₹999 a month plus GST. Wati's Growth plan is ₹2,999 a month, or ₹2,699 a month billed quarterly (checked 5 Dec 2026). Meta's message charges are separate on both." },
      { q: "Does Anril have a free trial?", a: "No. Demos are free, Monday to Saturday, 10 AM to 6 PM IST, online or at our Coimbatore office." },
      KEEP_NUMBER,
      REPLIES_IN_TAMIL,
    ],
    related: ["interakt-alternative", "aisensy-alternative"],
  },
  {
    slug: "interakt-alternative",
    path: "/interakt-alternative",
    kicker: "Compare",
    label: "Interakt alternative",
    title: "Interakt Alternative in India (2026): Price and Features Compared | Anril AI",
    description:
      "Interakt Growth costs ₹2,799/month plus tax, with AI as an add-on. Anril AI includes AI replies, lead scoring and call tracking, starting from ₹999/month.",
    h1: "Interakt alternative: Anril AI",
    quickAnswer: true,
    opening:
      "Anril AI is a WhatsApp AI agent and CRM from Coimbatore, and an alternative to Interakt. Interakt Growth costs ₹2,799 a month plus tax, and its WhatsApp AI Agents add-on is listed at ₹3,000. Anril starts from ₹999 a month plus GST with AI replies included, and adds Hot, Warm and Cold lead scoring and telecaller call tracking.",
    sections: [
      {
        h: "What Interakt offers",
        p: [
          "Interakt focuses on WhatsApp catalogue and commerce, with broadcasts as well. Its Growth plan, for WhatsApp and Instagram, is ₹2,799 a month plus tax, and an Instagram-only Starter plan is ₹999 a month plus tax. A WhatsApp AI Agents add-on is listed at ₹3,000.",
          CHECKED,
        ],
      },
      {
        h: "What Anril adds",
        p: [
          ANRIL_ONE_PLATFORM,
          "AI replies are part of Anril's Engage plan, not a separate add-on. The AI replies in each customer's own language, including Tamil, Tanglish and English, and understands voice notes.",
        ],
      },
      sideBySide("Interakt"),
      {
        h: "Who should stay with Interakt, and who should look at Anril",
        p: [
          "If you mainly sell products from a WhatsApp catalogue, Interakt is built for that. If most of your customers ask questions before they buy, as in education, real estate, clinics or car dealerships, and your team needs to know who to call first, book a free Anril demo and test it on your own enquiries.",
        ],
      },
    ],
    faqs: [
      bestAlternative("Interakt"),
      { q: "Is Anril an alternative to Interakt?", a: "Yes. Anril sends bulk WhatsApp campaigns and takes payments like Interakt, and also answers every enquiry with AI, scores leads Hot, Warm or Cold and tracks telecaller calls." },
      { q: "How much does Anril cost compared with Interakt?", a: "Anril plans start from ₹999 a month plus GST. Interakt's Growth plan is ₹2,799 a month plus tax, with a WhatsApp AI Agents add-on listed at ₹3,000 (checked 5 Dec 2026). Meta's message charges are separate on both." },
      REPLIES_IN_TAMIL,
      { q: "Does Anril have a free trial?", a: "No. Demos are free, Monday to Saturday, 10 AM to 6 PM IST, online or at our Coimbatore office." },
      KEEP_NUMBER,
    ],
    related: ["wati-alternative", "aisensy-alternative"],
  },
  {
    slug: "aisensy-alternative",
    path: "/aisensy-alternative",
    kicker: "Compare",
    label: "AiSensy alternative",
    title: "AiSensy Alternative in India (2026): Price and Features Compared | Anril AI",
    description:
      "AiSensy has a free plan and paid plans from ₹1,500/month. Anril AI adds AI replies, lead scoring, payments and call tracking, starting from ₹999/month.",
    h1: "AiSensy alternative: Anril AI",
    quickAnswer: true,
    opening:
      "Anril AI is a WhatsApp AI agent and CRM from Coimbatore, and an alternative to AiSensy. AiSensy has a free plan without bulk broadcasts, with paid plans at ₹1,500 and ₹3,200 a month and AI replies as a ₹1,350 a month add-on. Anril starts from ₹999 a month plus GST with AI replies included.",
    sections: [
      {
        h: "What AiSensy offers",
        p: [
          "AiSensy has a Free Forever plan to start with WhatsApp Business API; bulk broadcasts need a paid plan. Paid plans start with Basic at ₹1,500 a month and Pro at ₹3,200 a month. AI replies come as an AI Agent add-on at ₹1,350 a month for 1,000 AI messages.",
          CHECKED,
        ],
      },
      {
        h: "What Anril adds",
        p: [
          ANRIL_ONE_PLATFORM,
          "The AI replies in each customer's own language, including Tamil, Tanglish and English, and understands voice notes. Hot leads go to your team with the whole chat, so nobody has to read every conversation.",
        ],
      },
      sideBySide("AiSensy"),
      {
        h: "Who should stay with AiSensy, and who should look at Anril",
        p: [
          "If you want to try WhatsApp marketing at the lowest cost, AiSensy's free plan is a simple start. If you already get more enquiries than your team can answer and want them replied to, sorted and followed up in one place, book a free Anril demo and see it on your own enquiries.",
        ],
      },
    ],
    faqs: [
      bestAlternative("AiSensy"),
      { q: "Is Anril an alternative to AiSensy?", a: "Yes. Anril sends bulk WhatsApp campaigns like AiSensy, and also answers every enquiry with AI, scores leads Hot, Warm or Cold, takes payments and tracks telecaller calls in one platform." },
      { q: "How much does Anril cost compared with AiSensy?", a: "Anril plans start from ₹999 a month plus GST. AiSensy has a free plan without broadcasts, Basic at ₹1,500 and Pro at ₹3,200 a month, with an AI Agent add-on at ₹1,350 a month (checked 5 Dec 2026). Meta's message charges are separate on both." },
      { q: "Does Anril have a free plan?", a: "No. There is no free plan or free trial, but demos are free, Monday to Saturday, 10 AM to 6 PM IST." },
      KEEP_NUMBER,
      REPLIES_IN_TAMIL,
    ],
    related: ["wati-alternative", "interakt-alternative"],
  },
];
