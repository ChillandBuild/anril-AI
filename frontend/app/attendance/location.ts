// Up to 5 GPS readings over a few seconds; the most accurate one is kept; stops early once it is good enough (±20 m).

export const READS = 5;
export const GOOD_M = 20;
export const WAIT_MS = 15_000;

export interface Place {
  latitude: number;
  longitude: number;
  accuracy: number;
}

export interface Readings {
  best: Place | null;
  count: number;
}

export const NO_READINGS: Readings = { best: null, count: 0 };

export function addReading({ best, count }: Readings, { latitude, longitude, accuracy }: Place): Readings {
  return { best: !best || accuracy < best.accuracy ? { latitude, longitude, accuracy } : best, count: count + 1 };
}

export const isEnough = ({ best, count }: Readings) => count >= READS || (best !== null && best.accuracy <= GOOD_M);

/** Why there is no place: the person (or the phone) said no, or no fix came in time. */
export type NoPlace = "denied" | "timeout";

const EXACT: PositionOptions = { enableHighAccuracy: true, timeout: WAIT_MS, maximumAge: 0 };
// Indoors the satellites are often not found in time: a rough fix from WiFi / mobile towers, up to a minute old, beats none.
// The server still judges it by its accuracy.
const ROUGH: PositionOptions = { enableHighAccuracy: false, timeout: WAIT_MS, maximumAge: 60_000 };
const PERMISSION_DENIED = 1; // GeolocationPositionError.PERMISSION_DENIED

/** onDone comes once, also when the phone refuses or time is up (then with whatever was read so far, and why when that is
 * nothing). With nothing after a timeout it tries once more, roughly. → stops it early. */
export function readLocation(
  gps: Pick<Geolocation, "watchPosition" | "clearWatch"> | undefined,
  onReading: (readings: Readings) => void,
  onDone: (readings: Readings, why?: NoPlace) => void,
): () => void {
  let readings = NO_READINGS;
  let over = false;
  let stopTry = () => {};

  const finish = (why: NoPlace) => {
    if (over) return;
    over = true;
    stopTry();
    if (readings.best) onDone(readings);
    else onDone(readings, why);
  };

  const tryWith = (phone: NonNullable<typeof gps>, how: PositionOptions, last: boolean) => {
    // the phone may answer before watchPosition has even returned: then `ended` is set and the watch is cleared below
    const running: { watch?: number } = {};
    let ended = false;
    const end = (denied: boolean) => {
      if (ended) return;
      stopTry();
      if (denied || last || readings.best) finish(denied ? "denied" : "timeout");
      else tryWith(phone, ROUGH, true);
    };
    const timer = setTimeout(() => end(false), WAIT_MS);
    stopTry = () => {
      if (ended) return;
      ended = true;
      clearTimeout(timer);
      if (running.watch !== undefined) phone.clearWatch(running.watch);
    };
    running.watch = phone.watchPosition(
      ({ coords }) => {
        if (ended) return;
        readings = addReading(readings, coords);
        onReading(readings);
        if (isEnough(readings)) finish("timeout");
      },
      (error) => end(error?.code === PERMISSION_DENIED),
      how,
    );
    if (ended) phone.clearWatch(running.watch);
  };

  if (gps) tryWith(gps, EXACT, false);
  else finish("denied");
  return () => {
    over = true;
    stopTry();
  };
}
