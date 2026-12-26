// Which clock was on the wall at a given instant.
//
// Every nights row carries utc_offsets: [[from, to, minutes east of UTC], ...],
// taken from the stamps Google puts on each heart-rate sample. Laid end to end
// they say where you were, so a night in San Jose keeps reading as San Jose
// time after you fly home.
//
//   inside or between segments   that stretch's offset
//   after the newest one         the phone's zone: this is "now"
//   before the oldest one        home (PULSE_TZ), which is how rows from before
//                                utc_offsets existed were stored
//
// Plain minutes instead of a timeZone name because an offset is all there is:
// wall() moves the instant so its UTC fields read as the local clock.

export const NIGHT_CUTOFF_H = 4;

let home = "America/Chicago";
let segs = [];

export function setHome(tz) { if (tz) home = tz; }

/** rows: night_summary rows, any order. */
export function setZones(rows) {
  segs = (rows || []).flatMap((r) => r.utc_offsets || [])
    .map(([a, b, off]) => ({ a: Date.parse(a), b: Date.parse(b), off }))
    .sort((x, y) => x.a - y.a);
}

const deviceOffset = (d) => -d.getTimezoneOffset();

/** Minutes east of UTC in a named zone at instant d. */
export function offsetIn(tz, d) {
  const p = {};
  for (const part of new Intl.DateTimeFormat("en-CA", {
    timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
  }).formatToParts(d)) if (part.type !== "literal") p[part.type] = part.value;
  // hour12:false says "24" for midnight in some ICU versions.
  const wallMs = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second);
  return Math.round((wallMs - Math.floor(+d / 1000) * 1000) / 60000);
}

export function offsetAt(at) {
  const d = new Date(at), t = +d;
  // No zones at all: the demo, whose times are zoneless and so the browser's.
  if (home == null) return deviceOffset(d);
  if (segs.length && t > segs[segs.length - 1].b) return deviceOffset(d);
  let off = null;
  for (const s of segs) { if (s.a > t) break; off = s.off; }
  return off ?? offsetIn(home, d);
}
export function useDeviceZone() { home = null; segs = []; }

/** A Date whose UTC fields read as the wall clock at `at`. */
export const wall = (at, off = offsetAt(at)) => new Date(+new Date(at) + off * 60000);

export const clockOf = (at, off) => wall(at, off).toISOString().slice(11, 16);   // "23:42"
export const civilDay = (at, off) => wall(at, off).toISOString().slice(0, 10);   // "2026-12-26"
export const time12 = (at) => wall(at).toLocaleTimeString("en-US",
  { hour: "numeric", minute: "2-digit", timeZone: "UTC" });
export const monthDay = (at) => wall(at).toLocaleDateString("en-US",
  { month: "short", day: "numeric", timeZone: "UTC" });

/** The drinking night an instant belongs to: wall clock first, then minus 4h.
 *  Same rule as drinkNight() in lib/night.js and drink_night() in schema.sql. */
export const nightOf = (at, off) =>
  new Date(+wall(at, off) - NIGHT_CUTOFF_H * 3600_000).toISOString().slice(0, 10);

/** Wall-clock time on a night's sheet -> the instant. Before the cutoff is the
 *  next calendar day. The offset depends on the instant and the instant on the
 *  offset, so settle it in two passes. */
export function instantOn(nightISO, hhmm) {
  const [hh, mm] = hhmm.split(":").map(Number);
  const [y, m, d] = nightISO.split("-").map(Number);
  const w = Date.UTC(y, m - 1, d + (hh < NIGHT_CUTOFF_H ? 1 : 0), hh, mm);
  let t = w - offsetAt(w) * 60000;
  t = w - offsetAt(t) * 60000;
  return new Date(t);
}
