# Broadcast writing guide: Astro Tamil - ORG

Status: THIN GUIDE. There is no broadcast result data to learn from yet.
Built 2026-12-05 from the Anril MCP connector for "Astro Tamil - ORG" (read-only).
Rules below come from the approved templates and one failed send, NOT from reply or read results.
Re-run this study after the first real broadcasts have been sent.

## 1. Data basis

- Broadcasts listed 2026-10-01 to 2026-12-05: 0. The broadcast list is empty.
- Template report (last 366 days): 1 template row. points_5_english, 1 broadcast, sent 0, read 0, replied 0, hot leads 0. Last attempt 2026-10-30. Nothing was delivered.
- Why it is thin: the account is a trial opened 2026-10-05. About 1,333 messages went out this month, but all by auto-messages and chat replies. Those have no per-template results in the tools.
- Metric: none possible. Reply rate and read rate both have nothing to rank. No top 5 vs bottom 5 comparison was done.
- What I could read: the text, category, language, buttons and approval status of 53 templates.
- Status of those 53: all APPROVED. None rejected. 43 marketing, 9 utility, 1 authentication.
- What I could not read: per-template delivery, read and reply results; send-time results; opt-out data; why points_5_english sent 0.

## 2. What worked

Nothing is proven by results. These patterns are only what Meta approved and the owner chose to use. Treat them as the house style, not as winners.

1. Warm Tamil greeting plus the name variable first. Example: "வணக்கம் {{1}} 🙏" or "Vanakkam {{1}} 🙏".
2. One clear question that matches a life worry. Example: "Marriage, job, money – is your next question on your mind?"
3. One price offer with a deadline. Example: "Today only: ₹49 → ₹29" or "only till 12 tonight".
4. One trust line. Example: "150+ experienced Tamil astrologers" and "No per-minute charges".
5. Every template has exactly one button that names the action. Example: "Ask now", "See Rahu Kalam", "Ask privately".
6. A Tamil and an English twin for each template, plus an "overseas" twin. Overseas wording says "in your own city's local time" and uses "50% OFF" not rupee amounts.

## 3. What failed

Only one failure is visible. The rest is unknown, so these are risks, not findings.

1. points_5_english was sent once on 2026-10-30 and reached 0 people (sent 0, read 0). The tool gives no reason. Possible causes: wrong number format, blocked sender, or an unapproved template at that time. Check in Anril before reusing it.
2. Same message, two categories. English "paid_question_not_sent" and "payment_failed_link" are UTILITY. Their Tamil twins are MARKETING. Marketing sends are priced and limited differently from utility. Expect a Tamil utility text to be re-labelled as marketing.
3. A dropped name blank. "points_3_english" starts "🎁  just for you!" with a double space and no name (0 variables). It reads like a broken template.
4. "points_5_tamil" has {{1}} glued to the word "நன்றி" with no space or comma ("நன்றி{{1}}!"). A name will print joined to the word. A later v2 template fixed this.
5. Promises that may breach Meta marketing rules: "Your question and answer are not saved in the chat – complete privacy", and "You lose this gift. You get it only once". Both are approved today, but they are the kind of wording that gets rejected on a new template.

## 4. Rules for writing Astro Tamil broadcasts

1. Write Tamil first, in spoken Tamil with English loanwords (app, offer, question, gift). Then write the English twin.
2. Open with "வணக்கம் {{1}} 🙏". Always put a space or comma between the name and the next word.
3. Keep it to about 4 short blocks (greeting, question, offer, trust line). The longest templates (followup_reminder, login_template) run 8 or more lines.
4. One topic, one offer, one button. Never put two prices in the first line.
5. Use at most 3 emoji. Put one at the start and one on the offer line.
6. State the price as "₹49 → ₹29" and a real deadline ("today", "till 12 tonight"). Do not invent a deadline that is not enforced.
7. Name the trust line once: "150+ experienced Tamil astrologers" or "No per-minute charges".
8. Button text is a verb phrase in the same language as the body. Example: "இப்பவே கேளுங்க".
9. Label the category honestly. Payment receipts and "we got your question" are UTILITY. Offers and discounts are MARKETING. Never hide an offer inside a utility message.
10. Send only to people who opted in. For overseas numbers use the overseas wording (local time, percent off, no rupee price).

## 5. Example templates rewritten by the rules (DRAFTS, not submitted to Meta)

Prices and deadlines are placeholders. The owner must confirm them before use.

### Draft A: win-back, Tamil (marketing)

Body:
வணக்கம் {{1}} 🙏

உங்க ஊருக்கான ராகு காலம், நல்ல நேரம், ராசி பலன் – AstroTamil-ல இலவசமா பாருங்க.

மனசுல ஒரு கேள்வி இருந்தா, 150+ தமிழ் ஜோதிடர்கள் உங்க ஜாதகத்தைப் பார்த்து பதில் சொல்வாங்க. நிமிஷக் கணக்கு இல்ல.

Button: இன்றைய பஞ்சாங்கம் பாருங்க
Category: MARKETING. Language: ta.

### Draft B: win-back, English (marketing)

Body:
Vanakkam {{1}} 🙏

Your own city's Rahu kalam, nalla neram and rasi palan are free on AstroTamil.

Got a question on your mind? 150+ experienced Tamil astrologers answer from your horoscope. No per-minute charges.

✅ Today only: first question ₹49 → ₹29

Button: Ask my question
Category: MARKETING. Language: en.

Why these follow the rules: name after the greeting, one offer, one trust line, one verb button, 2 emoji at most, no promise of privacy or "only once".
