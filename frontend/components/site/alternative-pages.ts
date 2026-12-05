import type { Landing } from "./landing-content";

// "[Competitor] alternative" pages. Competitor facts come only from each vendor's own India pricing page,
// read 13 Nov 2026 (the same check as the comparison article). Re-check before changing any number (decision D6).
// Rules: we make Anril, say so; no negative claims about the other tool; where we could not verify something, we don't say it.
// Anril's public price is only "from ₹999 a month"; per-plan prices are shared on a call.

const CHECKED = "Prices checked on 13 November 2026 on the vendor's India pricing page. Meta's WhatsApp message charges apply separately on every tool.";

const ANRIL_ONE_PLATFORM =
  "Anril puts AI replies, a CRM with Hot, Warm and Cold lead scoring, bulk WhatsApp campaigns, payment links and orders, and telecaller call tracking in one platform, so an enquiry is followed from the first message to the sale.";

export const ALTERNATIVE_PAGES: readonly Landing[] = [
  {
    slug: "wati-alternative",
    path: "/wati-alternative",
    kicker: "Compare",
    label: "Wati alternative",
    title: "Wati Alternative for Indian Businesses (2026) | Anril AI",
    description:
      "Looking for a Wati alternative? Anril AI gives AI replies, lead scoring, bulk WhatsApp, payments and telecaller call tracking in one platform. Plans from ₹999/month.",
    h1: "Wati alternative: Anril AI",
    opening:
      "Anril AI is a WhatsApp AI agent and CRM from Coimbatore, India, and an alternative to Wati for businesses that get many enquiries. Like Wati, it sends bulk WhatsApp campaigns on the official API and answers chats with AI. It also scores every lead Hot, Warm or Cold, takes payments and tracks telecaller calls in the same place. Plans start from ₹999 a month plus GST.",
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
      {
        h: "Who should stay with Wati, and who should look at Anril",
        p: [
          "If your team is happy building its own bot flows and mainly needs a shared inbox and broadcasts, Wati is a mature choice. If you want enquiries answered by AI, sorted by how ready they are to buy, and followed up by phone and payment link from one dashboard, book a free Anril demo and compare it on your own enquiries.",
        ],
      },
    ],
    faqs: [
      { q: "Is Anril an alternative to Wati?", a: "Yes. Anril sends bulk WhatsApp campaigns and replies with AI like Wati, and also adds Hot, Warm and Cold lead scoring, payment links and orders, and telecaller call tracking in the same platform." },
      { q: "How much does Anril cost compared with Wati?", a: "Anril plans start from ₹999 a month plus GST. Wati's Growth plan is ₹2,999 a month, or ₹2,699 a month billed quarterly (checked 13 Nov 2026). Meta's message charges are separate on both." },
      { q: "Does Anril have a free trial?", a: "No. Demos are free, Monday to Saturday, 10 AM to 6 PM IST, online or at our Coimbatore office." },
      { q: "Can I keep my WhatsApp number if I move to Anril?", a: "Yes. Your existing number can be connected to Anril. We set it up with you." },
    ],
    related: ["interakt-alternative", "aisensy-alternative"],
  },
  {
    slug: "interakt-alternative",
    path: "/interakt-alternative",
    kicker: "Compare",
    label: "Interakt alternative",
    title: "Interakt Alternative for Indian Businesses (2026) | Anril AI",
    description:
      "Looking for an Interakt alternative? Anril AI answers every enquiry with AI, scores leads, sends bulk WhatsApp, takes payments and tracks sales calls. From ₹999/month.",
    h1: "Interakt alternative: Anril AI",
    opening:
      "Anril AI is a WhatsApp AI agent and CRM from Coimbatore, India, and an alternative to Interakt for businesses that get many enquiries. It answers chats with AI, scores every lead Hot, Warm or Cold, sends bulk WhatsApp campaigns, takes Razorpay payments and tracks telecaller calls in one platform. Plans start from ₹999 a month plus GST.",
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
      {
        h: "Who should stay with Interakt, and who should look at Anril",
        p: [
          "If you mainly sell products from a WhatsApp catalogue, Interakt is built for that. If most of your customers ask questions before they buy, as in education, real estate, clinics or car dealerships, and your team needs to know who to call first, book a free Anril demo and test it on your own enquiries.",
        ],
      },
    ],
    faqs: [
      { q: "Is Anril an alternative to Interakt?", a: "Yes. Anril sends bulk WhatsApp campaigns and takes payments like Interakt, and also answers every enquiry with AI, scores leads Hot, Warm or Cold and tracks telecaller calls." },
      { q: "How much does Anril cost compared with Interakt?", a: "Anril plans start from ₹999 a month plus GST. Interakt's Growth plan is ₹2,799 a month plus tax, with a WhatsApp AI Agents add-on listed at ₹3,000 (checked 13 Nov 2026). Meta's message charges are separate on both." },
      { q: "Does Anril reply in Tamil?", a: "Yes. It replies in each customer's own language, including Tamil, Tanglish and English, and understands voice notes." },
      { q: "Does Anril have a free trial?", a: "No. Demos are free, Monday to Saturday, 10 AM to 6 PM IST, online or at our Coimbatore office." },
    ],
    related: ["wati-alternative", "aisensy-alternative"],
  },
  {
    slug: "aisensy-alternative",
    path: "/aisensy-alternative",
    kicker: "Compare",
    label: "AiSensy alternative",
    title: "AiSensy Alternative for Indian Businesses (2026) | Anril AI",
    description:
      "Looking for an AiSensy alternative? Anril AI gives AI replies, Hot/Warm/Cold lead scoring, bulk WhatsApp, payments and call tracking in one platform. From ₹999/month.",
    h1: "AiSensy alternative: Anril AI",
    opening:
      "Anril AI is a WhatsApp AI agent and CRM from Coimbatore, India, and an alternative to AiSensy for businesses that get many enquiries. It sends bulk WhatsApp campaigns on the official API, answers chats with AI, scores every lead Hot, Warm or Cold, takes payments and tracks telecaller calls in one platform. Plans start from ₹999 a month plus GST.",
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
      {
        h: "Who should stay with AiSensy, and who should look at Anril",
        p: [
          "If you want to try WhatsApp marketing at the lowest cost, AiSensy's free plan is a simple start. If you already get more enquiries than your team can answer and want them replied to, sorted and followed up in one place, book a free Anril demo and see it on your own enquiries.",
        ],
      },
    ],
    faqs: [
      { q: "Is Anril an alternative to AiSensy?", a: "Yes. Anril sends bulk WhatsApp campaigns like AiSensy, and also answers every enquiry with AI, scores leads Hot, Warm or Cold, takes payments and tracks telecaller calls in one platform." },
      { q: "How much does Anril cost compared with AiSensy?", a: "Anril plans start from ₹999 a month plus GST. AiSensy has a free plan without broadcasts, Basic at ₹1,500 and Pro at ₹3,200 a month, with an AI Agent add-on at ₹1,350 a month (checked 13 Nov 2026). Meta's message charges are separate on both." },
      { q: "Does Anril have a free plan?", a: "No. There is no free plan or free trial, but demos are free, Monday to Saturday, 10 AM to 6 PM IST." },
      { q: "Can I keep my WhatsApp number if I move to Anril?", a: "Yes. Your existing number can be connected to Anril. We set it up with you." },
    ],
    related: ["wati-alternative", "interakt-alternative"],
  },
];
