import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NO_READINGS, WAIT_MS, addReading, isEnough, readLocation, type Place, type Readings } from "./location";

const place = (accuracy: number, latitude = 11, longitude = 77): Place => ({ latitude, longitude, accuracy });

/** The loop of the old page (checkin.js, locate), word for word apart from the screen: what is kept, after how many readings. */
function oldPage(readingsSent: Place[]) {
  const READS = 5, GOOD_M = 20;
  let best: Place | null = null, readings = 0, over = false;
  for (const coords of readingsSent) {
    if (over) break;
    readings++;
    if (!best || coords.accuracy < best.accuracy) best = { latitude: coords.latitude, longitude: coords.longitude, accuracy: coords.accuracy };
    if (readings >= READS || best.accuracy <= GOOD_M) over = true;
  }
  return { best, count: readings, over };
}

function newPage(readingsSent: Place[]) {
  let readings: Readings = NO_READINGS;
  for (const coords of readingsSent) {
    if (isEnough(readings)) break;
    readings = addReading(readings, coords);
  }
  return { ...readings, over: isEnough(readings) };
}

describe("which reading is kept", () => {
  it.each([
    ["none", []],
    ["one weak", [place(80)]],
    ["good at once", [place(12)]],
    ["exactly 20 m is good enough", [place(60), place(20), place(5)]],
    ["20.4 m is not", [place(20.4), place(30)]],
    ["the best of five, not the last", [place(90), place(40, 1, 2), place(70), place(55), place(60), place(1)]],
    ["the first of two equals", [place(50, 1, 1), place(50, 2, 2)]],
  ])("%s: the same as the old page", (_name, sent) => {
    expect(newPage(sent)).toEqual(oldPage(sent));
  });

  it("the same as the old page for 500 random walks", () => {
    let seed = 7;
    const next = () => (seed = (seed * 48271) % 2147483647) / 2147483647;
    for (let i = 0; i < 500; i++) {
      const sent = Array.from({ length: Math.floor(next() * 8) }, () => place(next() * 120, next() * 90, next() * 180));
      expect(newPage(sent)).toEqual(oldPage(sent));
    }
  });
});

describe("readLocation", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  function gps() {
    const phone = {
      send: (reading: { coords: Place }) => void reading,
      refuse: (error?: { code: number }) => void error,
      watchPosition: vi.fn((ok: (p: never) => void, no: (e: never) => void) => {
        phone.send = ok as never;
        phone.refuse = no as never;
        return 0; // a real watch id can be 0
      }),
      clearWatch: vi.fn(),
    };
    return phone;
  }

  it("asks for exact, fresh readings", () => {
    const phone = gps();
    readLocation(phone as never, vi.fn(), vi.fn());
    expect(phone.watchPosition.mock.calls[0]).toHaveLength(3);
    expect((phone.watchPosition.mock.calls[0] as unknown[])[2]).toEqual({ enableHighAccuracy: true, timeout: 15_000, maximumAge: 0 });
  });

  it("stops the watch after the fifth reading and tells it once", () => {
    const phone = gps(), done = vi.fn(), reading = vi.fn();
    readLocation(phone as never, reading, done);
    [90, 60, 70, 65, 80, 5].forEach((accuracy) => phone.send({ coords: place(accuracy) }));
    vi.advanceTimersByTime(WAIT_MS * 2);
    expect(reading).toHaveBeenCalledTimes(5);
    expect(done).toHaveBeenCalledExactlyOnceWith({ best: place(60), count: 5 });
    expect(phone.clearWatch).toHaveBeenCalledWith(0);
  });

  it("keeps what it has after 15 seconds, or when the phone gives an error", () => {
    for (const end of [(p: ReturnType<typeof gps>) => p.refuse(), () => vi.advanceTimersByTime(WAIT_MS)]) {
      const phone = gps(), done = vi.fn();
      readLocation(phone as never, vi.fn(), done);
      phone.send({ coords: place(48) });
      expect(done).not.toHaveBeenCalled();
      end(phone);
      expect(done).toHaveBeenCalledExactlyOnceWith({ best: place(48), count: 1 });
    }
  });

  it("a phone without location is done at once with nothing", () => {
    const done = vi.fn();
    readLocation(undefined, vi.fn(), done);
    expect(done).toHaveBeenCalledExactlyOnceWith(NO_READINGS, "denied");
  });

  it("refused: done at once, said to be a refusal, not tried again", () => {
    const phone = gps(), done = vi.fn();
    readLocation(phone as never, vi.fn(), done);
    phone.refuse({ code: 1 });
    expect(done).toHaveBeenCalledExactlyOnceWith(NO_READINGS, "denied");
    expect(phone.watchPosition).toHaveBeenCalledOnce();
  });

  it.each([
    ["the phone's timeout", (p: ReturnType<typeof gps>) => p.refuse({ code: 3 })],
    ["no position", (p: ReturnType<typeof gps>) => p.refuse({ code: 2 })],
    ["our own 15 seconds", () => vi.advanceTimersByTime(WAIT_MS)],
  ])("nothing found (%s): tries once more with a rough, recent fix", (_name, end) => {
    const phone = gps(), done = vi.fn();
    readLocation(phone as never, vi.fn(), done);
    end(phone);
    expect(done).not.toHaveBeenCalled();
    expect(phone.clearWatch).toHaveBeenCalledWith(0);
    expect(phone.watchPosition).toHaveBeenCalledTimes(2);
    expect((phone.watchPosition.mock.calls[1] as unknown[])[2]).toEqual({ enableHighAccuracy: false, timeout: 15_000, maximumAge: 60_000 });
    phone.send({ coords: place(400) });
    vi.advanceTimersByTime(WAIT_MS);
    expect(done).toHaveBeenCalledExactlyOnceWith({ best: place(400), count: 1 });
  });

  it("nothing found the second time either: done, said to be a timeout", () => {
    const phone = gps(), done = vi.fn();
    readLocation(phone as never, vi.fn(), done);
    vi.advanceTimersByTime(WAIT_MS * 2);
    expect(done).toHaveBeenCalledExactlyOnceWith(NO_READINGS, "timeout");
    expect(phone.watchPosition).toHaveBeenCalledTimes(2);
    expect(phone.clearWatch).toHaveBeenCalledTimes(2);
  });

  it("a phone that answers inside watchPosition still gets its retry, and both watches are cleared", () => {
    const done = vi.fn();
    let id = 0;
    const phone = {
      watchPosition: vi.fn((_ok: unknown, no: (e: { code: number }) => void) => {
        const mine = ++id;
        if (mine === 1) no({ code: 3 });
        return mine;
      }),
      clearWatch: vi.fn(),
    };
    readLocation(phone as never, vi.fn(), done);
    expect(phone.watchPosition).toHaveBeenCalledTimes(2);
    expect(phone.clearWatch).toHaveBeenCalledWith(1);
    vi.advanceTimersByTime(WAIT_MS);
    expect(phone.clearWatch).toHaveBeenCalledWith(2);
    expect(done).toHaveBeenCalledExactlyOnceWith(NO_READINGS, "timeout");
  });

  it("says nothing more after it was stopped", () => {
    const phone = gps(), done = vi.fn(), reading = vi.fn();
    readLocation(phone as never, reading, done)();
    phone.send({ coords: place(5) });
    vi.advanceTimersByTime(WAIT_MS);
    expect(reading).not.toHaveBeenCalled();
    expect(done).not.toHaveBeenCalled();
    expect(phone.clearWatch).toHaveBeenCalled();
  });
});
