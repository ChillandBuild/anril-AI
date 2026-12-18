"use client";
import { useEffect, useMemo, useState } from "react";

type Who = "them" | "us";
export type Enquiry = { channel: string; dot: string; msgs: [Who, string][]; end: string };

// Three made-up enquiries for three different businesses, one per channel, in the languages Anril replies in.
export const ENQUIRIES: Enquiry[] = [
  {
    channel: "WhatsApp",
    dot: "var(--teal-l)",
    msgs: [
      ["them", "Fees evvalavu? Weekend batch irukka?"],
      ["us", "₹4,500 a month. Saturday and Sunday, 10 am. Shall I book a free demo class?"],
      ["them", "Ok, Saturday book pannunga."],
    ],
    end: "Hot lead sent to a telecaller with the full chat",
  },
  {
    channel: "Instagram",
    dot: "#E1306C",
    msgs: [
      ["them", "Is the 2BHK near OMR still available? Can I visit Sunday?"],
      ["us", "Yes, it is. Sunday 11 am or 4 pm. Which suits you?"],
      ["them", "4 pm."],
    ],
    end: "Site visit booked for Sunday, 4 pm",
  },
  {
    channel: "Facebook",
    dot: "#1877F2",
    msgs: [
      ["them", "Price for 50 pieces, delivery to Madurai?"],
      ["us", "₹180 each, so ₹9,000. Free delivery to Madurai in 3 days."],
      ["them", "Send the payment link."],
    ],
    end: "Payment link sent · ₹9,000",
  },
];

export type Frame = { ms: number; shown: number; typing: boolean; hot: boolean; done: boolean; fade: boolean };

/** One enquiry as a list of frames: each message appears (Anril's after a typing bubble), then HOT, then the
 *  hand-off line, then everything fades before the next enquiry. */
function framesFor(e: Enquiry): Frame[] {
  const f: Frame[] = [{ ms: 400, shown: 0, typing: false, hot: false, done: false, fade: false }];
  e.msgs.forEach(([who], i) => {
    if (who === "us") f.push({ ms: 1100, shown: i, typing: true, hot: false, done: false, fade: false });
    f.push({ ms: who === "us" ? 900 : 1300, shown: i + 1, typing: false, hot: false, done: false, fade: false });
  });
  const n = e.msgs.length;
  f.push({ ms: 500, shown: n, typing: false, hot: true, done: false, fade: false });
  f.push({ ms: 3100, shown: n, typing: false, hot: true, done: true, fade: false });
  f.push({ ms: 500, shown: n, typing: false, hot: true, done: true, fade: true });
  return f;
}

/** Plays the example enquiries in a loop, one message at a time. Used by the login panel and the home hero.
 *  Visitors who ask for reduced motion get the first enquiry finished and still. */
export function useChatDemo() {
  const [k, setK] = useState(0);
  const [p, setP] = useState(0);
  const [still, setStill] = useState(false);
  const enquiry = ENQUIRIES[k];
  const frames = useMemo(() => framesFor(enquiry), [enquiry]);

  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setStill(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    if (still) return;
    const id = window.setTimeout(() => {
      if (p + 1 < frames.length) setP(p + 1);
      else {
        setP(0);
        setK((k + 1) % ENQUIRIES.length);
      }
    }, frames[p].ms);
    return () => window.clearTimeout(id);
  }, [still, p, k, frames]);

  const frame: Frame = still
    ? { ms: 0, shown: enquiry.msgs.length, typing: false, hot: true, done: true, fade: false }
    : frames[p];
  return { k, enquiry, frame };
}
