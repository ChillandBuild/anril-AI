/** Meta's carousel rules that apply across cards (one card's own rules live in template-rules.ts). */

export type CarouselCardShape = {
  header_media_type: "IMAGE" | "VIDEO";
  header_media_url: string;
  body_text: string;
  buttons: { type: "QUICK_REPLY" | "URL"; text: string }[];
};

export const MIN_CARDS = 2;
export const MAX_CARDS = 10;

/** A card counts once it has its media link and its text. */
export function isComplete(c: CarouselCardShape): boolean {
  return !!c.header_media_url.trim() && !!c.body_text.trim();
}

/** The button pattern Meta compares between cards: the types, in order (texts may differ). */
export function buttonPattern(c: CarouselCardShape): string {
  return c.buttons.filter((b) => b.text.trim()).map((b) => b.type).join("+");
}

/** Meta rejects a carousel unless every card has the same media type and the same buttons. */
export function shapeProblems(cards: CarouselCardShape[]): { media: boolean; buttons: boolean } {
  const done = cards.filter(isComplete);
  return {
    media: new Set(done.map((c) => c.header_media_type)).size > 1,
    buttons: new Set(done.map(buttonPattern)).size > 1,
  };
}

/** The card list with card i moved one place left (-1) or right (+1). */
export function moveCard<T>(cards: T[], i: number, dir: -1 | 1): T[] {
  const j = i + dir;
  if (j < 0 || j >= cards.length) return cards;
  const next = [...cards];
  [next[i], next[j]] = [next[j], next[i]];
  return next;
}

/** What a Catalogue item gives a card. */
export type CatalogCardSource = { name: string; price_paise: number | null; thumbnail_url?: string | null };

export const CARD_TEXT_MAX = 160;

/** Meta takes JPG and PNG card pictures. The Catalogue upload keeps whatever file was added, so check the link. */
export function catalogPhotoState(item: CatalogCardSource): "ok" | "none" | "type" {
  const url = item.thumbnail_url?.trim();
  if (!url) return "none";
  return /\.(jpe?g|png)$/i.test(url.split(/[?#]/)[0]) ? "ok" : "type";
}

export function catalogItemHasPhoto(item: CatalogCardSource): boolean {
  return catalogPhotoState(item) === "ok";
}

/** "₹8,900" (paise only when there are some); empty when there is no price. */
export function priceLabel(paise: number | null | undefined): string {
  if (!paise || paise <= 0) return "";
  return `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: paise % 100 ? 2 : 0, maximumFractionDigits: 2 })}`;
}

/** "Pick from Catalogue": the item's photo and "<name> · ₹<price>" (name only when it has no price). */
export function cardFromCatalogItem(item: CatalogCardSource): { header_media_url: string; body_text: string } {
  const name = item.name.replace(/[{}]/g, "").replace(/\s+/g, " ").trim();
  const price = priceLabel(item.price_paise);
  const tail = price ? ` · ${price}` : "";
  return {
    header_media_url: catalogItemHasPhoto(item) ? item.thumbnail_url!.trim() : "",
    body_text: name.slice(0, Math.max(0, CARD_TEXT_MAX - tail.length)).trimEnd() + tail,
  };
}
