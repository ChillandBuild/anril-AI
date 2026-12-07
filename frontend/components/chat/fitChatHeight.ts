export interface FitChatHeightInput {
  /** window.innerHeight. */
  viewportHeight: number;
  /** Where the transcript starts, measured from the top of the page (not the screen). */
  transcriptTop: number;
  /** Everything under the transcript inside the chat: the message field, notes, buttons. */
  belowHeight: number;
  /** Breathing room kept under the message field. */
  reserve: number;
  /** On a short screen the chat stops shrinking here and the page scrolls instead. */
  min: number;
}

/** Height for the transcript so the whole chat, message field included, fits on one screen. */
export function fitChatHeight({ viewportHeight, transcriptTop, belowHeight, reserve, min }: FitChatHeightInput): number {
  return Math.max(min, Math.round(viewportHeight - transcriptTop - belowHeight - reserve));
}
