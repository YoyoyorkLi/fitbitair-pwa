// public/zone.js (the browser's clock) and the offset half of lib/night.js.
//
//     node lib/zone.test.js
//
// The phone is pinned to Tokyo so "the phone's zone" can't pass for home or for
// San Jose by accident.
process.env.TZ = "Asia/Tokyo";
const z = await import("../public/zone.js");
const { drinkNight, localClock, currentZone, DEFAULT_TZ } = await import("./night.js");

let n = 0, failed = 0;
const eq = (label, got, want) => {
  n++;
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) failed++;
  console.log(`${ok ? "ok  " : "FAIL"}  ${label}${ok ? "" : `: got ${JSON.stringify(got)}, want ${JSON.stringify(want)}`}`);
};

// Chicago, a layover in Denver, then San Jose: the real Dec 20 2026.
z.setHome("America/Chicago");
z.setZones([
  { utc_offsets: [["2026-12-21T08:00:00Z", "2026-12-26T18:47:00Z", -480]] },
  { utc_offsets: [["2026-12-20T06:00:00Z", "2026-12-20T16:00:00Z", -360],
                  ["2026-12-20T17:00:00Z", "2026-12-20T20:00:00Z", -420],
                  ["2026-12-20T21:00:00Z", "2026-12-21T07:59:00Z", -480]] },
  {}, { utc_offsets: null },
]);
eq("before any stamp: home", z.clockOf("2026-12-19T08:25:00Z"), "02:25");
eq("before any stamp, summer: home with DST", z.clockOf("2026-07-04T17:00:00Z"), "12:00");
eq("layover", z.clockOf("2026-12-20T18:00:00Z"), "11:00");
eq("in the air: the zone you left", z.clockOf("2026-12-20T20:30:00Z"), "13:30");
eq("San Jose bedtime", z.clockOf("2026-12-26T09:00:00Z"), "01:00");
eq("San Jose, 12-hour", z.time12("2026-12-26T09:00:00Z"), "1:00 AM");
eq("San Jose calendar day", z.civilDay("2026-12-26T07:30:00Z"), "2026-12-25");
eq("3 AM in San Jose is still last night", z.nightOf("2026-12-26T11:00:00Z"), "2026-12-25");
eq("newer than the last sync: the phone's zone", z.clockOf("2026-12-27T00:00:00Z"), "09:00");

// A time typed on a past night's sheet is on that night's clock, and comes back.
for (const [night, hhmm, iso] of [
  ["2026-12-22", "21:00", "2026-12-23T05:00:00.000Z"],
  ["2026-12-22", "01:30", "2026-12-23T09:30:00.000Z"],
  ["2026-12-15", "21:00", "2026-12-16T03:00:00.000Z"],
  ["2026-12-31", "02:00", "2026-12-31T17:00:00.000Z"],
]) {
  const at = z.instantOn(night, hhmm);
  eq(`sheet ${night} ${hhmm}`, [at.toISOString(), z.clockOf(at), z.nightOf(at)], [iso, hhmm, night]);
}

// Same answer as the server's rule, in a named zone and at an offset.
for (const iso of ["2026-03-08T09:30:00Z", "2026-11-01T06:30:00Z", "2026-11-01T07:30:00Z", "2027-01-01T08:00:00Z"]) {
  const off = z.offsetIn("America/Chicago", new Date(iso));
  eq(`parity ${iso}`, [z.nightOf(iso, off), drinkNight(new Date(iso), off)], Array(2).fill(drinkNight(new Date(iso), "America/Chicago")));
}
eq("tap clock at an offset", localClock(new Date("2026-12-27T07:42:00Z"), -480), "11:42 PM");
eq("tap clock, half-hour zone", localClock(new Date("2026-12-27T07:42:00Z"), 330), "1:12 PM");

// What the tap endpoint falls back on.
const now = new Date("2026-12-26T19:00:00Z");
const sb = (res) => { const q = { select: () => q, not: () => q, order: () => q, limit: async () => { if (res instanceof Error) throw res; return res; } }; return { from: () => q }; };
const row = (to, off) => ({ data: [{ utc_offsets: [["2026-12-01T00:00:00Z", to, off]] }] });
eq("tap: last synced offset", await currentZone(sb(row("2026-12-26T18:47:00Z", -480)), now), -480);
eq("tap: UTC is a real offset", await currentZone(sb(row("2026-12-26T18:47:00Z", 0)), now), 0);
eq("tap: stale means home", await currentZone(sb(row("2026-12-20T00:00:00Z", -480)), now), DEFAULT_TZ);
eq("tap: column missing means home", await currentZone(sb({ data: null, error: { message: "no column" } }), now), DEFAULT_TZ);
eq("tap: network down means home", await currentZone(sb(new Error("x")), now), DEFAULT_TZ);

z.useDeviceZone();
eq("demo: the browser's zone", z.clockOf(new Date(2026, 8, 5, 21, 15)), "21:15");

if (failed) { console.error(`\n${failed} of ${n} failed`); process.exit(1); }
console.log(`\nall ${n} time zone checks pass`);
