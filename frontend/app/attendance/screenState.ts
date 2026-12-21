import { attendance, type ScreenNow } from "@/lib/attendancePublic";
import { Store } from "./store";

export interface ScreenState {
  now: ScreenNow | null;
  /** The code shown would no longer work and no new one can be fetched. */
  offline: boolean;
}

const RETRY_S = 5;
const SLEEP_S = 30; // the office QR is off, or the link is old
const STILL_GOOD_S = 90; // a code works for about 90 seconds after the next one has appeared (officeqr.py VALID_STEPS)

/** The office tablet: nobody touches it, so it asks again forever, whatever happens. */
export class ScreenStore extends Store<ScreenState> {
  private timer: ReturnType<typeof setTimeout> | undefined;
  private goodUntil = 0;

  constructor(private readonly token: string) {
    super({ now: null, offline: false });
  }

  protected begin() {
    void this.ask();
  }

  protected end() {
    clearTimeout(this.timer);
  }

  private async ask() {
    const here = this.stillHere();
    let wait = RETRY_S;
    try {
      const now = await attendance.screen(this.token);
      if (!here()) return;
      wait = now.state === "on" ? now.next_in + 0.3 : SLEEP_S;
      this.goodUntil = Date.now() + (wait + STILL_GOOD_S) * 1000;
      this.set({ now, offline: false });
    } catch {
      if (!here()) return;
      if (Date.now() > this.goodUntil) this.set({ offline: true });
    }
    this.timer = setTimeout(() => void this.ask(), wait * 1000);
  }
}
