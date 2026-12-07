// The Business Kit: three copy-paste prompts, one per place information can live in Anril
// (spec docs/superpowers/specs/2026-12-06-knowledge-three-drawers-design.md, section 10):
//   Profile    - who the business is (one box on the Profile tab)
//   Situations - "when the customer says X, do Y" cards (Situations tab > Paste many)
//   Knowledge  - reference facts, uploaded as a file (Knowledge tab)
// The client pastes a prompt into ChatGPT (or any assistant), answers its questions, and
// pastes the result into the matching place. Draft copy, reviewed by the owner before release.

// The Profile prompt: the owner pastes it into ChatGPT (or any assistant), answers a few
// questions, and pastes the result into the one Profile box.
export const PROFILE_PROMPT = `I'm setting up Anril, an AI assistant that replies to my customers on WhatsApp. Help me write the "Profile" of my business: one short text that tells Anril who it is speaking for and how to behave.

First, use what you already know about my business from our past chats or files. If you don't have enough, interview me: ask ONE question at a time, in simple words, and wait for my answer.

Write the Profile with EXACTLY these 8 headings, in capital letters, in this order, each on its own line:

ABOUT US
HOW CUSTOMERS BUY
WHO WE TALK TO
HOW TO SOUND
YOUR JOB IN EVERY CONVERSATION
WHAT YOU MUST NEVER DO
BUSINESS HOURS AND CONTACT
WHAT ANRIL SAYS WHEN IT BRINGS IN YOUR TEAM

Strict rules:
- Use my own words and my own wording for greetings and phrases. Do not polish or rewrite them.
- Never invent anything. If I skip a question, leave that heading empty.
- Do not write opening hours, phone numbers or prices. Opening hours and contact details live in Anril's Settings, and prices live on the Services page.
- Keep the whole Profile under 1,000 words. Short lines, plain words, no tables.
- If I describe situations like "when the customer says X, do Y", do not put them under the headings and do not put them in the Profile.

When done, show me the full Profile, and nothing else, in one block so I can copy it into Anril. Then, in a separate message after it, list any "when the customer says X, do Y" rules I described under the line FOR SITUATIONS, one per line, and tell me: "Paste the FOR SITUATIONS list into Situations (Paste many), not into the Profile."`;

// The Situations prompt: the owner pastes it into ChatGPT (or any assistant) together with their
// rulebook, and pastes the WHEN/DO blocks it writes into Situations > Paste many.
export const SITUATIONS_PROMPT = `I'm setting up Anril, an AI assistant that replies to my customers on WhatsApp. Below is my rulebook (rules, policies, "if the customer says X, do Y" instructions). Turn it into Situations.

A Situation has two lines:
WHEN: the customer's situation or question, up to 160 characters.
DO: what Anril should say or do, in about 1 to 2 sentences (never more than 800 characters).

Write at most 10 Situations: pick the 10 that matter most. If I have more rules than that, tell me in a separate message after the blocks.

Write each Situation as one block, and leave ONE blank line between blocks. Example:

WHEN: The customer asks for a discount
DO: Say prices are fixed. Offer to share this month's offer, then ask if they want to book.

WHEN: The customer is angry or says they want a refund
DO: Apologise once, say a team member will call within the hour, and hand the chat over to a person.

Strict rules:
- Keep my own wording. Do not polish, shorten or rewrite my phrases.
- One situation per block. If a rule covers two situations, write two blocks.
- Leave out prices, opening hours and phone numbers (they live in other places in Anril).
- Leave out follow-up messages for customers who go silent (Anril's Auto messages handle those).
- Leave out rules that apply to every message, such as tone or greetings. Those belong in the Profile.
- Never invent anything. If a rule is unclear, skip it and tell me about it in a separate message after the blocks. Do not put anything except WHEN/DO blocks in the part I copy.

Here is my rulebook:
`;

// The Knowledge prompt: the owner pastes it into ChatGPT (or any assistant) together with their
// FAQs, policies and product details, and uploads the facts it writes as a file on the Knowledge tab.
export const KNOWLEDGE_PROMPT = `I'm setting up Anril, an AI assistant that replies to my customers on WhatsApp. Below is material about my business (FAQs, policies, product or service details, delivery and returns). Rewrite it as a plain list of FACTS that Anril can look up when a customer asks.

Write it with short headings (for example DELIVERY, RETURNS, PAYMENT, PRODUCT DETAILS, FREQUENTLY ASKED QUESTIONS) and short lines under each. Use "Q:" and "A:" lines for questions and answers.

Strict rules:
- Facts only. Do not tell Anril what to do. Do not use "always", "never", "must" or "you should". If something I pasted is an instruction (for example "when a customer is angry, apologise"), leave it out of the file. It belongs in Situations or the Profile.
- Keep my own words and my exact numbers, dates, addresses and links. Never invent anything. If a fact is unclear, leave it out of the file.
- Leave out prices that belong on the Services page. Leave out opening hours and phone numbers (they live in Anril's Settings).
- Plain English, no tables, no marketing language.

Only the facts go in the file you upload. Show me the facts as one block I can copy. Then, in a separate message after it, list what you left out under "INSTRUCTIONS LEFT OUT" and "UNCLEAR", so I can put the rules in Situations or the Profile and check the unclear facts myself.

Here is my material:
`;
