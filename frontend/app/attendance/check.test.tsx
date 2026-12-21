import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CheckPage } from "@/lib/attendancePublic";
import { CheckView } from "./CheckPage";
import { CheckStore, canSend, capture } from "./checkState";
import { checkPage, fakeApi, later, settle } from "./testing";

afterEach(() => vi.unstubAllGlobals());

const PHOTO = "data:image/jpeg;base64,AAAA";
const refused = () => Promise.reject(new Error("NotAllowedError"));

function phone({ camera = true, gps = true } = {}) {
  const track = { stop: vi.fn() };
  const stream = { getTracks: () => [track] };
  const it = {
    track,
    reading: (() => {}) as (accuracy: number) => void,
    /** 1 = refused; 3 = timed out */
    noLocation: (() => {}) as (code?: number) => void,
    clearWatch: vi.fn(),
    getUserMedia: vi.fn(() => (camera ? Promise.resolve(stream) : refused())),
  };
  const geolocation = {
    watchPosition: vi.fn((ok: (p: object) => void, no: (e: { code: number }) => void) => {
      it.reading = (accuracy) => ok({ coords: { latitude: 11.5, longitude: 77.25, accuracy } });
      it.noLocation = (code = 1) => no({ code });
      return 3;
    }),
    clearWatch: it.clearWatch,
  };
  const nav = { mediaDevices: { getUserMedia: it.getUserMedia }, geolocation: gps ? geolocation : undefined };
  return { ...it, nav: () => nav as never, live: it, watchPosition: geolocation.watchPosition };
}

async function opened(page: Partial<CheckPage> = {}, more: Parameters<typeof fakeApi>[0] = {}, device = phone()) {
  const sent = fakeApi({
    "GET /check/T": [checkPage(page)],
    "POST /check/T/place": [{ ok: true, state: "inside", icon: "✅", text: "Inside office (100 m)" }],
    ...more,
  });
  const store = new CheckStore("T", device.nav);
  store.start();
  await settle();
  const html = () => renderToStaticMarkup(<CheckView state={store.get()} act={store} />);
  const line = (id: string) => store.get().checks.find((c) => c.id === id);
  return { store, sent, device, html, line };
}

/** Photo taken, location found. */
async function readyToSend(more: Parameters<typeof fakeApi>[0], page: Partial<CheckPage> = {}) {
  const it = await opened(page, more);
  it.device.live.reading(12.4);
  it.store.take(PHOTO);
  await settle();
  return it;
}

describe("the check-in page before sending", () => {
  it("is a spinner first, then name, company, checklist and buttons, with no way to choose a file", async () => {
    const store = new CheckStore("T");
    expect(renderToStaticMarkup(<CheckView state={store.get()} act={store} />)).toContain('role="status"');
    const { html } = await opened();
    for (const text of ["Check in · Asha", "Acme · WIFI", "Office internet · Match", "NOTE", "TAKE", "LOCATING"]) expect(html()).toContain(text);
    expect(html()).toContain("<video");
    expect(html()).not.toContain("<input");
    expect(html()).toMatch(/<button[^>]*disabled=""[^>]*>SEND</);
  });

  it("asks for the live front camera, without sound", async () => {
    const { device } = await opened();
    expect(device.getUserMedia).toHaveBeenCalledExactlyOnceWith({ video: { facingMode: "user", width: { ideal: 720 } }, audio: false });
  });

  it("can be sent only with a location and a photo", async () => {
    const { store, device, html } = await opened();
    device.live.reading(12);
    expect(canSend(store.get())).toBe(false);
    store.take(PHOTO);
    expect(canSend(store.get())).toBe(true);
    expect(html()).toMatch(/<button type="button" class="[^"]*">SEND</);
    store.retake();
    expect(canSend(store.get())).toBe(false);
  });

  it("ticks the selfie line when taken and takes the tick back for a new one", async () => {
    const { store, line } = await opened();
    store.take(null); // the camera had no picture yet
    expect(line("selfie")).toMatchObject({ icon: "⏳" });
    store.take(PHOTO);
    expect(line("selfie")).toMatchObject({ icon: "✅", text: "SELFIE TAKEN" });
    store.retake();
    expect(line("selfie")).toMatchObject({ icon: "⏳", text: "SELFIE BELOW" });
  });

  it("shows each reading, then asks the API whether the place is inside the office", async () => {
    const { store, device, line, sent, html } = await opened();
    device.live.reading(47.6);
    expect(store.get().where).toBe("FINDING 48 1/5");
    expect(html()).not.toContain("AGAIN");
    device.live.reading(12.4);
    expect(store.get().where).toBe("FOUND 12");
    expect(html()).toContain("AGAIN");
    await settle();
    expect(sent.at(-1)).toMatchObject({ path: "/check/T/place", body: { lat: 11.5, lng: 77.25, accuracy: 12.4 } });
    expect(line("loc")).toMatchObject({ icon: "✅", text: "Inside office (100 m)" });
  });

  it("field staff: the location alone is right, nobody is asked", async () => {
    const { device, line, sent } = await opened({ field: true });
    device.live.reading(15);
    await settle();
    expect(line("loc")).toMatchObject({ icon: "✅", text: "LOCATION OK 15" });
    expect(sent).toHaveLength(1);
  });

  it("an old answer about the place does not overwrite a newer reading", async () => {
    const slow = later<{ ok: boolean; icon: string; text: string }>();
    const { store, device, line } = await opened({}, { "POST /check/T/place": [slow.promise, { ok: true, icon: "✅", text: "Inside" }] });
    device.live.reading(10);
    store.locate();
    expect(store.get()).toMatchObject({ place: null, locating: true });
    device.live.reading(9);
    await settle();
    slow.answer({ ok: true, icon: "❌", text: "Outside" });
    await settle();
    expect(line("loc")).toMatchObject({ icon: "✅", text: "Inside" });
  });

  it("no internet while asking about the place does not stop anything", async () => {
    const { store, device, line } = await opened({ selfie: false }, { "POST /check/T/place": ["no internet"] });
    device.live.reading(10);
    await settle();
    expect(line("loc")).toMatchObject({ icon: "⏳" });
    expect(canSend(store.get())).toBe(true);
  });

  it("location refused or off: says so and lets them read it again", async () => {
    for (const device of [phone(), phone({ gps: false })]) {
      const { store, line, html } = await opened({}, {}, device);
      device.live.noLocation();
      expect(store.get().where).toBe("ALLOW LOCATION");
      expect(line("loc")).toMatchObject({ icon: "❌" });
      expect(html()).toContain("AGAIN");
      expect(canSend(store.get())).toBe(false);
    }
  });

  it("no GPS fix in time: tries once more, then says to go near a window (not to allow location), and cannot be sent", async () => {
    const { store, device, line, html } = await opened();
    device.live.noLocation(3);
    expect(device.watchPosition).toHaveBeenCalledTimes(2);
    expect(store.get().where).toBe("LOCATING");
    device.live.noLocation(3);
    expect(store.get().where).toBe("📍 Could not find your location. Step outside or near a window, then try again.");
    expect(html()).not.toContain("ALLOW LOCATION");
    expect(line("loc")).toMatchObject({ icon: "❌" });
    expect(html()).toContain("AGAIN");
    expect(canSend(store.get())).toBe(false);
  });

  it("no GPS fix, in Tamil: the same in Tamil", async () => {
    const { store, device } = await opened({ lang: "ta" });
    device.live.noLocation(3);
    device.live.noLocation(2);
    expect(store.get().where).toContain("ஜன்னல்");
  });

  it("the place check says the link is over: shows the page's own expired words before a selfie is taken", async () => {
    const { store, device, html } = await opened({}, {
      "GET /check/T": [checkPage(), { state: "expired", lang: "en", title: "⏱ This link has expired", text: "Send Hi." }],
      "POST /check/T/place": [{ ok: false }],
    });
    device.live.reading(10);
    await settle();
    expect(html()).toContain("⏱ This link has expired");
    expect(html()).not.toContain("<button");
    expect(device.track.stop).toHaveBeenCalled();
    expect(store.get().lost).toBe(false);
  });

  it("the place check says the company is paused: the paused page", async () => {
    const { device, html } = await opened({}, {
      "GET /check/T": [checkPage(), { state: "paused", lang: "en", title: "Acme", text: "Paused for now." }],
      "POST /check/T/place": [{ ok: false, paused: true, text: "Paused for now." }],
    });
    device.live.reading(10);
    await settle();
    expect(html()).toContain("Paused for now.");
    expect(html()).toContain("⏸");
  });

  it("the place check refused but the link still works (a bad reading): nothing changes", async () => {
    const { store, device, line } = await opened({}, { "POST /check/T/place": [{ ok: false }] });
    device.live.reading(10);
    await settle();
    expect(line("loc")).toMatchObject({ icon: "⏳" });
    expect(store.get().page?.state).toBe("open");
  });

  it("camera refused: says so and cannot be sent", async () => {
    const { store, device, html } = await opened({}, {}, phone({ camera: false }));
    device.live.reading(10);
    expect(html()).toContain("ALLOW CAMERA");
    expect(html()).toMatch(/<button[^>]*disabled=""[^>]*>TAKE</);
    expect(canSend(store.get())).toBe(false);
  });

  it("a surprise check needs no camera, only the location", async () => {
    const { store, device, html } = await opened({ kind: "check", selfie: false });
    expect(device.getUserMedia).not.toHaveBeenCalled();
    expect(html()).not.toContain("<video");
    device.live.reading(10);
    expect(canSend(store.get())).toBe(true);
  });

  it.each(["used", "expired", "paused"])("a link that is %s shows only the API's words", async (state) => {
    const { html, device, sent } = await opened({}, { "GET /check/T": [{ state, lang: "ta", title: "தலைப்பு", text: "விளக்கம்" }] });
    expect(html()).toContain("தலைப்பு");
    expect(html()).toContain("விளக்கம்");
    expect(html()).toContain('lang="ta"');
    expect(html()).not.toContain("<button");
    expect(device.getUserMedia).not.toHaveBeenCalled();
    expect(sent).toHaveLength(1);
  });

  it("no internet at the start: our own words in both languages, and it can be tried again", async () => {
    const { store, html } = await opened({}, { "GET /check/T": ["no internet", checkPage()] });
    expect(html()).toContain("Cannot connect.");
    expect(html()).toContain("இணைக்க முடியவில்லை.");
    await store.load();
    expect(html()).toContain("Check in · Asha");
  });

  it("too many people at once: the API's own words", async () => {
    const { html } = await opened({}, { "GET /check/T": [[429, { detail: "Too many people at once." }]] });
    expect(html()).toContain("Too many people at once.");
    expect(html()).not.toContain("Cannot connect.");
  });
});

describe("sending", () => {
  it("sends the photo, the place and the number of readings, then shows the answer and lets go of camera and GPS", async () => {
    const { store, sent, device, html } = await readyToSend({ "POST /check/T": [{ ok: true, message: "Checked in at 9:28 AM.\nOn time." }] });
    await store.send();
    expect(sent.at(-1)).toMatchObject({ method: "POST", path: "/check/T", body: { photo: PHOTO, lat: 11.5, lng: 77.25, accuracy: 12.4, readings: 1 } });
    for (const text of ["✅", "Checked in at 9:28 AM.\nOn time.", "CLOSE"]) expect(html()).toContain(text);
    expect(html()).not.toContain("<button");
    expect(device.track.stop).toHaveBeenCalled();
    expect(device.clearWatch).toHaveBeenCalledWith(3);
  });

  it("a double tap sends once, and says it is sending", async () => {
    const slow = later();
    const { store, sent, html } = await readyToSend({ "POST /check/T": [slow.promise] });
    const taps = [store.send(), store.send()];
    expect(html()).toContain("SENDING");
    expect(html()).toMatch(/<button[^>]*disabled=""[^>]*>SEND</);
    store.retake();
    store.locate();
    expect(store.get()).toMatchObject({ photo: PHOTO, sending: true });
    slow.answer({ ok: true, message: "Done" });
    await Promise.all(taps);
    await store.send();
    expect(sent.filter((s) => s.path === "/check/T" && s.method === "POST")).toHaveLength(1);
  });

  it("a final refusal ends the page with a warning", async () => {
    const { store, html } = await readyToSend({ "POST /check/T": [{ ok: false, message: "2 km from HQ. Not accepted." }] });
    await store.send();
    for (const text of ["⚠️", "2 km from HQ. Not accepted.", "CLOSE"]) expect(html()).toContain(text);
  });

  it("retry: shows why, they take another photo and send again", async () => {
    const { store, sent, device, html } = await readyToSend({
      "POST /check/T": [{ ok: false, retry: true, message: "Take a selfie first." }, { ok: true, message: "Done" }],
    });
    await store.send();
    expect(html()).toContain("Take a selfie first.");
    expect(device.track.stop).not.toHaveBeenCalled();
    store.retake();
    store.take(`${PHOTO}BB`);
    await store.send();
    expect(sent.at(-1)).toMatchObject({ body: { photo: `${PHOTO}BB` } });
    expect(store.get().done).toEqual({ ok: true, message: "Done" });
  });

  it.each([["no internet", "no internet"], ["a server error", [502, {}]]])(
    "%s on Send, and the link is used now: says it was most likely saved, to look on WhatsApp, and does not send again",
    async (_name, lost) => {
      const { store, sent, html, device } = await readyToSend({
        "POST /check/T": [lost as never],
        "GET /check/T": [checkPage(), { state: "used", lang: "en", title: "✅ This link was already used", text: "Send Hi." }],
      });
      await store.send();
      expect(sent.at(-1)).toMatchObject({ method: "GET", path: "/check/T" });
      for (const text of ["What you sent was most likely saved.", "Look on WhatsApp for the confirmation."]) expect(html()).toContain(text);
      expect(html()).not.toContain("<button");
      expect(device.track.stop).toHaveBeenCalled();
      await store.send();
      expect(sent.filter((s) => s.method === "POST" && s.path === "/check/T")).toHaveLength(1);
    },
  );

  it("lost answer in Tamil: the Tamil words", async () => {
    const { store, html } = await readyToSend({
      "POST /check/T": ["no internet"],
      "GET /check/T": [checkPage({ lang: "ta" }), { state: "used", lang: "ta", title: "x", text: "y" }],
    }, { lang: "ta" });
    await store.send();
    expect(html()).toContain("பெரும்பாலும் சேமிக்கப்பட்டது");
  });

  it("lost answer and the page can't be asked either: the next send's \"link used\" is checked, and it says most likely saved", async () => {
    const { store, html } = await readyToSend({
      "POST /check/T": ["no internet", { ok: false, message: "This link has expired or was already used." }],
      "GET /check/T": [checkPage(), "no internet", { state: "used", lang: "en", title: "used", text: "Send Hi." }],
    });
    await store.send();
    expect(html()).toContain("NO INTERNET");
    expect(canSend(store.get())).toBe(true);
    await store.send();
    expect(html()).toContain("What you sent was most likely saved.");
  });

  it("a refusal without a lost answer before it is shown as it is (the page is not asked again)", async () => {
    const { store, sent, html } = await readyToSend({ "POST /check/T": [{ ok: false, message: "Link expired." }] });
    await store.send();
    expect(html()).toContain("Link expired.");
    expect(sent.filter((s) => s.method === "GET")).toHaveLength(1);
  });

  it("no internet: says so, keeps the photo, and the same can be sent again", async () => {
    const { store, html } = await readyToSend({ "POST /check/T": ["no internet", { ok: true, message: "Done" }] });
    await store.send();
    expect(html()).toContain("NO INTERNET");
    expect(canSend(store.get())).toBe(true);
    await store.send();
    expect(html()).toContain("Done");
  });
});

describe("leaving the page", () => {
  it("lets go of camera and GPS, also when the camera opens only afterwards", async () => {
    const early = await opened();
    early.store.stop();
    expect(early.device.track.stop).toHaveBeenCalled();
    expect(early.device.clearWatch).toHaveBeenCalledWith(3);

    const late = later();
    const device = phone();
    device.getUserMedia.mockReturnValue(late.promise as never);
    const { store } = await opened({}, {}, device);
    store.stop();
    late.answer({ getTracks: () => [device.track] });
    await settle();
    expect(device.track.stop).toHaveBeenCalled();
    expect(store.get().camera).toBeNull();
  });
});

describe("the photo", () => {
  it("is 480 wide in the camera's own shape, JPEG at 0.8", () => {
    const drawImage = vi.fn();
    const canvas = { width: 0, height: 0, getContext: () => ({ drawImage }), toDataURL: vi.fn(() => PHOTO) };
    const video = { videoWidth: 720, videoHeight: 1280 };
    expect(capture(video as never, canvas as never)).toBe(PHOTO);
    expect(drawImage).toHaveBeenCalledWith(video, 0, 0, 480, 853);
    expect([canvas.width, canvas.height]).toEqual([480, 853]);
    expect(canvas.toDataURL).toHaveBeenCalledWith("image/jpeg", 0.8);
  });

  it("is not taken before the camera shows a picture", () => {
    expect(capture({ videoWidth: 0, videoHeight: 0 } as never, {} as never)).toBeNull();
  });
});
