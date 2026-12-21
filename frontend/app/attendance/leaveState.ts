import {
  attendance, endedAs, isLost, sentenceOf, type ClosedPage, type LeavePage, type LeaveSend, type SendAnswer,
} from "@/lib/attendancePublic";
import { Store } from "./store";

export interface LeaveState {
  page: LeavePage | ClosedPage | null;
  /** Set when the page could not be loaded; the API's words, or "". */
  failed: string | null;
  message: string;
  sending: boolean;
  done: SendAnswer | null;
  /** The answer to the send never came, and the link is used now: most likely saved. */
  lost: boolean;
}

const EMPTY: LeaveState = { page: null, failed: null, message: "", sending: false, done: null, lost: false };

export class LeaveStore extends Store<LeaveState> {
  /** A send got no answer: it may have used the link, so a refusal of the next one is checked against the page. */
  private unsure = false;

  constructor(private readonly token: string) {
    super(EMPTY);
  }

  protected begin() {
    void this.load();
  }

  async load() {
    const here = this.stillHere();
    this.set(EMPTY);
    try {
      const page = await attendance.leavePage(this.token);
      if (here()) this.set({ page });
    } catch (error) {
      if (here()) this.set({ failed: sentenceOf(error) });
    }
  }

  async send(form: LeaveSend) {
    const { page, sending } = this.state;
    if (sending || page?.state !== "open") return;
    const here = this.stillHere();
    this.set({ sending: true, message: "" });
    try {
      const answer = await attendance.leaveSend(this.token, form);
      if (!here()) return;
      if (!answer.ok && answer.retry) this.set({ sending: false, message: answer.message });
      else if (answer.ok || !this.unsure || !(await this.endedNow(here))) {
        if (here()) this.set({ sending: false, done: answer });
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

  /** After a lost answer: true when the link is over now (used = most likely saved), or when the page was left meanwhile. */
  private async endedNow(here: () => boolean): Promise<boolean> {
    const ended = await endedAs(() => attendance.leavePage(this.token));
    if (!here()) return true;
    if (ended) this.set(ended.state === "used" ? { sending: false, lost: true } : { sending: false, page: ended });
    return ended !== null;
  }
}
