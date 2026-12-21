import { NO_SERVER, PublicApiError, attendance, isLost, sentenceOf, type Home, type LinkPage } from "@/lib/attendancePublic";
import { Store } from "./store";

export interface DashboardState {
  /** The page of the link: its button, or why there is none. */
  link: LinkPage | null;
  home: Home | null;
  /** Set when nothing could be loaded; the API's words, or "". */
  failed: string | null;
  /** What came of the last thing they did. */
  message: string;
  busy: boolean;
}

const EMPTY: DashboardState = { link: null, home: null, failed: null, message: "", busy: false };

// The session lives in this tab only, under the link it came from: another link must show its own button.
const KEY = "staff-attendance";

const saved = {
  read(token: string): string {
    try {
      const { token: from, session } = JSON.parse(sessionStorage.getItem(KEY) ?? "{}");
      return from === token && typeof session === "string" ? session : "";
    } catch {
      return "";
    }
  },
  write(token: string, session: string) {
    try {
      if (session) sessionStorage.setItem(KEY, JSON.stringify({ token, session }));
      else sessionStorage.removeItem(KEY);
    } catch {
      // storage blocked: it then works until the page is reloaded
    }
  },
};

const isOver = (error: unknown) => error instanceof PublicApiError && error.status === 401;

/** "My attendance": the link's button → a session → the month calendar and the rest. */
export class DashboardStore extends Store<DashboardState> {
  private session = "";
  private asked = 0;

  constructor(private readonly token: string) {
    super(EMPTY);
  }

  protected begin() {
    this.session = saved.read(this.token);
    void this.load();
  }

  /** A used link still opens while its session lives. */
  async load() {
    this.set(EMPTY);
    await (this.session ? this.show() : this.showLink(this.token));
  }

  private keep(session: string) {
    this.session = session;
    saved.write(this.token, session);
  }

  private async showLink(token: string) {
    const here = this.stillHere();
    try {
      const link = await attendance.linkPage(token);
      if (here()) this.set({ link, home: null, busy: false });
    } catch (error) {
      if (here()) this.set({ failed: sentenceOf(error), busy: false });
    }
  }

  /** The button. A link preview must not use the link up, so opening the page alone does not. */
  async open() {
    const { link, busy } = this.state;
    if (busy || link?.state !== "ready") return;
    const here = this.stillHere();
    this.set({ busy: true, message: "" });
    try {
      const { session } = await attendance.openSession(this.token);
      if (session) this.keep(session);
      if (!here()) return;
      // refused: "ended" is what the API says of a link it does not know; a fresh one can be refused too (dashboard switched off)
      await (session ? this.show() : this.showLink("ended"));
    } catch (error) {
      if (!here()) return;
      // the answer was lost, but the press may have used the link: then there is no session to be had, and the button is dead
      const now = isLost(error) ? await attendance.linkPage(this.token).catch(() => null) : null;
      if (!here()) return;
      if (now && now.state !== "ready") this.set({ link: now, busy: false, message: "" });
      else this.set({ busy: false, message: this.trouble(error) });
    }
  }

  /** The month, or the day (its month then); "" = this month. */
  async show(month = "", day = "", message = "") {
    const here = this.stillHere();
    const turn = ++this.asked; // quick taps: the last one wins
    this.set({ busy: true });
    try {
      const home = await attendance.home(this.session, month, day);
      if (here() && turn === this.asked) this.set({ home, message, busy: false });
    } catch (error) {
      if (!here() || turn !== this.asked) return;
      if (isOver(error)) await this.over();
      else if (this.state.home) this.set({ busy: false, message: this.trouble(error) });
      else this.set({ busy: false, failed: sentenceOf(error) });
    }
  }

  /** The leave form's address on this site, or null when it could not be made (the message then says why). */
  async apply(): Promise<string | null> {
    const answer = await this.act(() => attendance.applyLeave(this.session));
    if (answer) this.set({ busy: false });
    return answer && new URL(answer.url, "https://x").pathname;
  }

  async cancel(what: "leave" | "request", id: number) {
    const answer = await this.act(() => attendance.cancel(this.session, what, id));
    if (answer) await this.show(this.state.home?.month, this.state.home?.day ?? "", answer.message);
  }

  private async act<T>(work: () => Promise<T>): Promise<T | null> {
    if (this.state.busy) return null;
    const here = this.stillHere();
    this.set({ busy: true, message: "" });
    try {
      const answer = await work();
      return here() ? answer : null;
    } catch (error) {
      if (!here()) return null;
      if (isOver(error)) await this.over();
      else this.set({ busy: false, message: this.trouble(error) });
      return null;
    }
  }

  async selfie(markId: number): Promise<Blob | null> {
    try {
      return await attendance.selfie(this.session, markId);
    } catch (error) {
      if (isOver(error)) await this.over();
      return null;
    }
  }

  close() {
    void this.over();
  }

  /** The session is over: nothing of theirs stays on the screen. */
  private async over() {
    this.keep("");
    const { home, link: shown } = this.state;
    if (shown?.state === "ended") return;
    if (!home) return this.showLink(this.token);
    const link: LinkPage = { state: "ended", lang: home.lang, title: home.texts["dash.ended"], text: home.texts["dash.endedP"], hello: "", button: "" };
    this.set({ ...EMPTY, link });
  }

  private trouble(error: unknown): string {
    return sentenceOf(error) || NO_SERVER[(this.state.home ?? this.state.link)?.lang ?? "en"];
  }
}
