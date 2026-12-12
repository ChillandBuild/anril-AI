import { CONTACT_EMAIL } from "./content";
import type { FaqEntry } from "./schema";

// Plain-text answers: the page shows them and the FAQPage schema quotes them, so the two always match.

export const HOME_FAQ: readonly FaqEntry[] = [
  {
    q: "What is Anril AI?",
    a: "Anril AI is a business growth platform from India, used by businesses in India and overseas. It sends WhatsApp campaigns, replies to customer enquiries with AI, scores leads as Hot, Warm or Cold, takes payments and orders, and tracks telecaller calls, all in one place.",
  },
  {
    q: "How much does Anril AI cost?",
    a: "Plans start from ₹999 a month (plus GST). Your exact plan depends on how many replies and users you need. WhatsApp message charges from Meta are separate.",
  },
  {
    q: "Which channels does it work on?",
    a: "WhatsApp, Instagram DMs, Facebook Messenger and Telegram.",
  },
  {
    q: "Does the AI reply in Tamil?",
    a: "Yes. It replies in each customer's own language: Tamil, English, Tanglish or any other language. It also understands voice notes.",
  },
  {
    q: "Can I keep my existing WhatsApp number?",
    a: "Yes. Your number can be connected to Anril. If you don't need bulk campaigns, you can keep using the WhatsApp Business app with your chats.",
  },
  {
    q: "Is there a free trial?",
    a: "There's no free trial, but demos are free and unlimited, online or at our Coimbatore office.",
  },
  {
    q: "Can I cancel anytime?",
    a: "Yes. You can upgrade, downgrade or cancel anytime. The current month isn't refunded.",
  },
  {
    q: "Who is Anril AI for?",
    a: "Businesses that get a lot of enquiries: schools and colleges, study-abroad consultants, hospitals and clinics, real estate, and D2C brands, in India and overseas.",
  },
  {
    q: "Do you build websites?",
    a: "Yes. We build static, dynamic and AI-powered websites for businesses, made to your needs.",
  },
  {
    q: "Where is Anril AI based?",
    a: "2, Sree Narayana Guru Road, Mission Road, Saibaba Koil, Coimbatore, Tamil Nadu 641011. Open Monday to Saturday, 10 AM to 6 PM.",
  },
];

export const AUDIT_FAQ: readonly FaqEntry[] = [
  {
    q: "Is the audit really free?",
    a: "Yes. There is no charge, and you do not have to buy anything.",
  },
  {
    q: "How will I get my audit?",
    a: "We send it to the WhatsApp number you give. Our team may also call you to explain it.",
  },
  {
    q: "I don't have a website yet. Can I still ask?",
    a: "Yes. Leave the website box empty. We will tell you how your business appears online today and what a website could do for you.",
  },
];

export const WEBSITE_FAQ: readonly FaqEntry[] = [
  {
    q: "Do you build websites?",
    a: "Yes. We build static, dynamic and AI-powered websites for businesses, made to your needs.",
  },
  {
    q: "How much does a website cost?",
    a: "It depends on the number of pages and features you need. Message us on WhatsApp and we'll send a clear quote.",
  },
  {
    q: "Can I update the website myself?",
    a: "Yes, with a dynamic website you can update your own content.",
  },
  {
    q: "Can you add an AI chat to my existing website?",
    a: "Yes. Anril AI can answer visitors on your website chat, and those enquiries come into the same dashboard as WhatsApp, Instagram and Facebook.",
  },
  {
    q: "Where are you based?",
    a: "Coimbatore, Tamil Nadu. We work with businesses across India and overseas.",
  },
];

export const PRICING_FAQ: readonly FaqEntry[] = [
  {
    q: "How much does Anril AI cost?",
    a: `Plans start from ₹999 a month (plus GST). The exact price depends on the modules, AI replies and users you need. WhatsApp message charges from Meta are separate. Email ${CONTACT_EMAIL} or book a demo for your plan.`,
  },
  {
    q: "What will my quote include?",
    a: "The modules we suggest for your business, the price, how billing works, taxes, and how WhatsApp message charges from Meta are handled.",
  },
  {
    q: "Is there a setup fee?",
    a: "Only on monthly plans. Quarterly and yearly plans have no setup fee.",
  },
  {
    q: "Can I change or cancel my plan?",
    a: "Yes, upgrade, downgrade or cancel anytime. The current month isn't refunded.",
  },
  {
    q: "Do you give GST invoices?",
    a: "Yes.",
  },
  {
    q: "Do you serve businesses outside India?",
    a: "Yes. Plans for overseas businesses are priced in US dollars.",
  },
  {
    q: "Can I see it working before I decide?",
    a: "Yes. Book a demo and we will show you Anril AI answering enquiries like the ones your business gets.",
  },
  {
    q: "Which channels does it work on?",
    a: "WhatsApp, Instagram, Facebook Messenger, Telegram and web chat, with phone calls through CallIQ.",
  },
  {
    q: "How do I get started?",
    a: "Tell us how enquiries reach you today and who follows them up. We will suggest the modules that fit and take you through setup.",
  },
];
