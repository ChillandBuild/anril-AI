// What the chat offers for sending a template, by reply-window state.
// When the 24-hour WhatsApp window is closed, the warning banner's "Send one ›" is the only way in.
export type ClosedChatActions = {
  bannerLink: boolean;
  quickButton: boolean;
  barText: string;
};

export function closedChatActions({ replyLocked }: { replyLocked: boolean }): ClosedChatActions {
  // Phone and desktop offer the same single link; the phone just shows it in a one-line banner.
  if (replyLocked) return { bannerLink: true, quickButton: false, barText: "Reply window closed" };
  return { bannerLink: false, quickButton: true, barText: "" };
}

// Feedback controls on an AI reply show only on the message you point at.
// Laptop: hover or keyboard focus. Phone: tap (selected). A choice already made always stays visible.
export function feedbackVisible(s: {
  isPhone: boolean;
  hovered: boolean;
  focused: boolean;
  selected: boolean;
  given: boolean;
}): boolean {
  if (s.given || s.focused) return true;
  return s.isPhone ? s.selected : s.hovered;
}

// The same rule as CSS (the page decides phone vs laptop with md: classes). Opacity, not display:none,
// so Tab still reaches the buttons; on a phone the hidden buttons also ignore taps.
export const FEEDBACK_REVEAL_CLASS =
  "opacity-0 max-md:pointer-events-none focus-visible:opacity-100 group-focus-within/msg:opacity-100 md:group-hover/msg:opacity-100 max-md:group-data-[selected=true]/msg:pointer-events-auto max-md:group-data-[selected=true]/msg:opacity-100";
