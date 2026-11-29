import { describe, expect, it } from "vitest";
import { buttonPattern, cardFromCatalogItem, catalogItemHasPhoto, catalogPhotoState, isComplete, moveCard, shapeProblems, type CarouselCardShape, type CatalogCardSource } from "./carousel-rules";

const card = (o: Partial<CarouselCardShape> = {}): CarouselCardShape => ({
  header_media_type: "IMAGE",
  header_media_url: "https://example.com/a.jpg",
  body_text: "Soft silk · ₹2,450",
  buttons: [{ type: "URL", text: "Order" }, { type: "QUICK_REPLY", text: "Ask price" }],
  ...o,
});

describe("carousel rules", () => {
  it("counts a card once it has media and text", () => {
    expect(isComplete(card())).toBe(true);
    expect(isComplete(card({ header_media_url: " " }))).toBe(false);
  });

  it("compares button types in order, not their words", () => {
    expect(buttonPattern(card())).toBe("URL+QUICK_REPLY");
    expect(buttonPattern(card({ buttons: [{ type: "URL", text: "" }] }))).toBe("");
  });

  it("flags mixed media and mixed buttons across finished cards only", () => {
    expect(shapeProblems([card(), card({ buttons: [{ type: "URL", text: "Buy" }, { type: "QUICK_REPLY", text: "Price?" }] })])).toEqual({ media: false, buttons: false });
    expect(shapeProblems([card(), card({ header_media_type: "VIDEO" })]).media).toBe(true);
    expect(shapeProblems([card(), card({ buttons: [{ type: "URL", text: "Order" }] })]).buttons).toBe(true);
    expect(shapeProblems([card(), card({ header_media_type: "VIDEO", header_media_url: "" })]).media).toBe(false);
  });

  it("moves a card left or right and stays put at the ends", () => {
    expect(moveCard(["a", "b", "c"], 1, -1)).toEqual(["b", "a", "c"]);
    expect(moveCard(["a", "b", "c"], 2, 1)).toEqual(["a", "b", "c"]);
  });
});

describe("cardFromCatalogItem", () => {
  const item = (o: Partial<CatalogCardSource> = {}): CatalogCardSource => ({
    name: "Kanchi pattu",
    price_paise: 890000,
    thumbnail_url: "https://cdn.example.com/p.jpg",
    ...o,
  });
  it("uses the photo and 'name · ₹price'", () => {
    expect(cardFromCatalogItem(item())).toEqual({ header_media_url: "https://cdn.example.com/p.jpg", body_text: "Kanchi pattu · ₹8,900" });
  });
  it("is name only when there is no price", () => {
    expect(cardFromCatalogItem(item({ price_paise: null })).body_text).toBe("Kanchi pattu");
    expect(cardFromCatalogItem(item({ price_paise: 0 })).body_text).toBe("Kanchi pattu");
  });
  it("keeps paise when the price has them", () => {
    expect(cardFromCatalogItem(item({ price_paise: 24950 })).body_text).toBe("Kanchi pattu · ₹249.50");
  });
  it("drops braces so the name cannot become a variable", () => {
    expect(cardFromCatalogItem(item({ name: "Saree {{1}}", price_paise: null })).body_text).toBe("Saree 1");
  });
  it("stays within 160 letters by shortening the name", () => {
    const out = cardFromCatalogItem(item({ name: "x".repeat(300) })).body_text;
    expect(out.length).toBeLessThanOrEqual(160);
    expect(out.endsWith("· ₹8,900")).toBe(true);
  });
  it("only offers jpg and png photos, ignoring the query string and case", () => {
    expect(catalogPhotoState(item({ thumbnail_url: "https://x.co/a/P.JPEG?v=2" }))).toBe("ok");
    expect(catalogPhotoState(item({ thumbnail_url: "https://x.co/a.png" }))).toBe("ok");
    expect(catalogPhotoState(item({ thumbnail_url: "https://x.co/a.webp" }))).toBe("type");
    expect(catalogPhotoState(item({ thumbnail_url: "https://x.co/image_png" }))).toBe("type");
    expect(cardFromCatalogItem(item({ thumbnail_url: "https://x.co/a.webp" })).header_media_url).toBe("");
    expect(catalogPhotoState(item({ thumbnail_url: null }))).toBe("none");
  });
  it("has no media link without a photo", () => {
    expect(cardFromCatalogItem(item({ thumbnail_url: null })).header_media_url).toBe("");
    expect(catalogItemHasPhoto(item({ thumbnail_url: "  " }))).toBe(false);
    expect(catalogItemHasPhoto(item())).toBe(true);
  });
});
