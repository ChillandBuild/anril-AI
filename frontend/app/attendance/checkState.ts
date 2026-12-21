import {
  NO_FIX, attendance, endedAs, isLost, sentenceOf, type CheckLine, type CheckPage, type ClosedPage, type SendAnswer,
} from "@/lib/attendancePublic";
import { READS, readLocation, type NoPlace, type Place } from "./location";
import { Store } from "./store";

export interface CheckState {
  page: CheckPage | ClosedPage | null;
  /** Set when the page could not be loaded; the API's words, or "". */
  failed: string | null;
  checks: CheckLine[];
  camera: MediaStream | null;
  photo: string | null;
  place: Place | null;
  readings: number;
  locating: boolean;
  /** The sentence about the location. */
  where: string;
  /** The sentence under the send button. */
  message: string;
  sending: boolean;
  done: SendAnswer | null;
  /** The answer to the send never came, and the link is used now: most likely saved. */
  lost: boolean;
}

const EMPTY: CheckState = {
  page: null, failed: null, checks: [], camera: null, photo: null, place: null, readings: 0, locating: false, where: "", message: "",
  sending: false, done: null, lost: false,
};

const PHOTO_WIDTH = 480;
const PHOTO_QUALITY = 0.8;

export const fill = (text: string, values: Record<string, number>) =>
  Object.entries(values).reduce((out, [name, value]) => out.replace(`{${name}}`, String(value)), text);

export const canSend = (s: CheckState) =>
  s.page?.state === "open" && s.place !== null && (s.photo !== null || !s.page.selfie) && !s.sending && !s.done && !s.lost;

/** The picture the camera shows now, as the API wants it; null = the camera has no picture yet. */
export function capture(video: HTMLVideoElement, canvas = document.createElement("canvas")): string | null {
  if (!video.videoWidth) return null;
  canvas.width = PHOTO_WIDTH;
  canvas.height = Math.round((PHOTO_WIDTH * video.videoHeight) / video.videoWidth);
  canvas.getContext("2d")?.drawImage(video, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL("image/jpeg", PHOTO_QUALITY);
}

/** Check-in, check-out and the surprise check (location only). */
export class CheckStore extends Store<CheckState> {
  private stopLocating = () => {};
  /** A send got no answer: it may have used the link, so a refusal of the next one is checked against the page. */
  private unsure = false;

  constructor(private readonly token: string, private readonly phone: () => Pick<Navigator, "geolocation" | "mediaDevices"> = () => navigator) {
    super(EMPTY);
  }

  protected begin() {
    void this.load();
  }

  protected end() {
    this.stopLocating();
    this.state.camera?.getTracks().forEach((track) => track.stop());
  }

  async load() {
    const here = this.stillHere();
    this.set(EMPTY);
    try {
      const page = await attendance.checkPage(this.token);
      if (!here()) return;
      this.set({ page, checks: page.state === "open" ? page.checks : [] });
    } catch (error) {
      if (here()) this.set({ failed: sentenceOf(error) });
      return;
    }
    if (this.open?.selfie) void this.openCamera(this.open);
    this.locate();
  }

  private get open(): CheckPage | null {
    return this.state.page?.state === "open" ? this.state.page : null;
  }

  private tick(id: CheckLine["id"], icon: string, text?: string) {
    this.set({ checks: this.state.checks.map((line) => (line.id === id ? { ...line, icon, text: text || line.text } : line)) });
  }

  // The live front camera only: no file can be chosen anywhere on the page.
  private async openCamera({ texts }: CheckPage) {
    const here = this.stillHere();
    try {
      const camera = await this.phone().mediaDevices.getUserMedia({ video: { facingMode: "user", width: { ideal: 720 } }, audio: false });
      if (here()) this.set({ camera });
      else camera.getTracks().forEach((track) => track.stop());
    } catch {
      if (here()) this.set({ message: texts.camera });
    }
  }

  take(photo: string | null) {
    if (!photo || !this.open || this.state.sending) return;
    this.set({ photo });
    this.tick("selfie", "✅", this.open.texts.selfie_ok);
  }

  retake() {
    if (!this.open || this.state.sending) return;
    this.set({ photo: null });
    this.tick("selfie", "⏳", this.open.texts.selfie);
  }

  locate() {
    const page = this.open;
    if (!page || this.state.sending) return;
    this.stopLocating();
    this.set({ place: null, readings: 0, locating: true, where: page.texts.locating });
    this.tick("loc", "⏳");
    this.stopLocating = readLocation(
      this.phone().geolocation,
      ({ best, count }) => this.set({ where: fill(page.texts.finding, { m: Math.round(best?.accuracy ?? 0), n: count, of: READS }) }),
      ({ best, count }, why) => this.located(page, best, count, why),
    );
  }

  private located(page: CheckPage, place: Place | null, readings: number, why?: NoPlace) {
    if (!place) {
      this.set({ locating: false, where: why === "denied" ? page.texts.allow_location : NO_FIX[page.lang] });
      this.tick("loc", "❌");
      return;
    }
    const m = Math.round(place.accuracy);
    this.set({ locating: false, place, readings, where: fill(page.texts.found, { m }) });
    if (page.field) this.tick("loc", "✅", fill(page.texts.location_ok, { m }));
    else void this.askPlace(place);
  }

  /** Only for the checklist: the verdict is made when the page is sent. */
  private async askPlace(place: Place) {
    const here = this.stillHere();
    try {
      const answer = await attendance.checkPlace(this.token, { lat: place.latitude, lng: place.longitude, accuracy: place.accuracy });
      if (!here() || this.state.sending || this.state.done) return;
      // refused: the link is no longer good (old, used, company paused); the page's own words say which, before a selfie is taken
      if (!answer.ok) await this.endedNow(here, false);
      else if (this.state.place === place && answer.icon) this.tick("loc", answer.icon, answer.text);
    } catch {
      // the line stays "checking"; sending still works
    }
  }

  async send() {
    const { page, photo, place, readings } = this.state;
    if (!canSend(this.state) || page?.state !== "open" || !place) return;
    const here = this.stillHere();
    this.set({ sending: true, message: page.texts.sending });
    try {
      const { latitude: lat, longitude: lng, accuracy } = place;
      const answer = await attendance.checkSend(this.token, { photo, lat, lng, accuracy, readings });
      if (!here()) return;
      if (!answer.ok && answer.retry) this.set({ sending: false, message: answer.message });
      // after a lost answer, "expired or already used" may well mean the first send was saved
      else if (answer.ok || !this.unsure || !(await this.endedNow(here))) {
        if (here()) this.finish({ done: answer });
      }
    } catch (error) {
      if (!here()) return;
      if (isLost(error)) {
        this.unsure = true;
        if (await this.endedNow(here)) return;
      }
      this.set({ sending: false, message: sentenceOf(error) || page.texts.no_internet });
    }
  }

  /** Asks for the page again: true when its link is over (then the page shows that), or when the page was left meanwhile.
   * sent: after a send of this page, a used link means it was most likely saved. */
  private async endedNow(here: () => boolean, sent = true): Promise<boolean> {
    const ended = await endedAs(() => attendance.checkPage(this.token));
    if (!here()) return true;
    if (!ended) return false;
    this.finish(sent && ended.state === "used" ? { lost: true } : { page: ended });
    return true;
  }

  private finish(change: Partial<CheckState>) {
    this.end();
    this.set({ sending: false, camera: null, locating: false, ...change });
  }
}
