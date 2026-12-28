"""Push computed nights into Supabase.

    python -m pulse push [days]

The bridge between the two halves. Everything upstream of this file already
worked: `sync` pulls the Google Health API into SQLite, `metrics` turns it into
strain/recovery/sleep. This reads that output and upserts one row per night so
the PWA has something to read.

Runs from GitHub Actions hourly, and from a laptop for backfills. Idempotent:
the primary key is the night, so re-pushing an overlapping range overwrites
rather than duplicates.

Credentials come from the environment. Locally that means .env.local at the
repo root, which is gitignored; in Actions they are repository secrets. The service_role key
bypasses RLS, which is why this never runs anywhere near a browser.
"""
from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import config as cfg
from . import ingest
from . import metrics as mx
from . import render

# Google's own curve is ~2 s (measured: 36,000 samples/day). Storing that raw
# is 146 KB per night and 52 MB/year for detail no chart can resolve; at one
# minute it is 4.9 KB and pixel-identical at any sane chart width.
CURVE_BUCKET_SEC = 60

# hr_curve is one CIVIL DAY, 00:00 to 24:00 local.
#
# It used to be anchored on the sleep session (sleep_start - 6h to sleep_end
# + 2h), which meant roughly 09:00-17:30 of every day was simply never stored:
# the dashboard could not draw an afternoon because no afternoon existed in the
# database. Anchoring on midnight instead makes the Day tab agree with the
# other things on it -- steps, strain and zone_min were always civil-day totals
# for the row's own date, and the heart-rate curve was the one panel keeping
# different hours from its neighbours.
#
# A drinking session straddles this boundary (9pm-1am lands on two days), which
# is deliberate and handled in the browser: the PWA now picks drink markers by
# timestamp-within-the-drawn-window rather than by night key, and the day
# stepper walks across the split.
CURVE_DAY_H = 24


# ------------------------------------------------------------------- config
def _load_local_env():
    """.env.local for laptop runs. Actions injects the same names directly.

    pulse/ is a subdirectory of the fitbitair-pwa repo -- the PWA half
    (Vercel deploys from the repo root) and this half share the one .env.local
    at the repo root, one level up from cfg.ROOT.
    """
    try:
        text = (cfg.ROOT.parent / ".env.local").read_text()
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def _creds():
    _load_local_env()
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/")
    # The dashboard shows a REST URL; PostgREST paths are appended below, so
    # trim it back to the origin or every request doubles the /rest/v1.
    if url.endswith("/rest/v1"):
        url = url[: -len("/rest/v1")]
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
    if not url or not key:
        raise SystemExit(
            "Missing Supabase credentials.\n"
            "  Local : fill SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in .env.local (repo root)\n"
            "  CI    : add them as repository secrets\n"
            "See .env.example.")
    return url, key


# --------------------------------------------------------------------- http
def _request(url, key, path, payload=None, method="POST", prefer=None):
    body = None
    if payload is not None:
        body = json.dumps(payload, allow_nan=False).encode()
    headers = {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    if prefer:
        headers["Prefer"] = prefer
    req = urllib.request.Request(url + path, data=body, headers=headers, method=method)
    # Retrying a POST/PATCH here is safe even though the verb isn't normally
    # idempotent: every caller either upserts nights on their primary key or
    # PATCHes the single sync_state row, so replaying it changes nothing.
    # Same backoff as ingest.fetch() -- a 5xx/network blip here used to fail
    # the whole run with no second attempt.
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:400]
            if e.code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(f"supabase {e.code} on {method} {path}: {detail}") from None
        except urllib.error.URLError as e:
            if attempt < 3:
                time.sleep(1.0 * (attempt + 1))
                continue
            raise RuntimeError(f"cannot reach supabase: {e.reason}") from None


# ------------------------------------------------------------------ shaping
def _clean(v):
    """NaN/NaT/numpy scalars -> JSON-safe.

    json.dumps writes a bare NaN, which is valid Python and invalid JSON;
    PostgREST rejects the whole batch with a parse error that names no column.
    """
    if v is None:
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    if isinstance(v, (pd.Timestamp, datetime)):
        if pd.isna(v):
            return None
        # A naive wall-clock time does not say which zone it was in -- those go
        # through _instant() with their offset.
        if v.tzinfo is None:
            raise ValueError("naive timestamp: use _instant()")
        return v.isoformat()
    if isinstance(v, (np.ndarray, list, tuple)):
        return [_clean(x) for x in v]
    return v


def _instant(t, off):
    """A naive wall-clock time on a known offset -> the UTC instant it was."""
    if t is None or pd.isna(t):
        return None
    return f"{pd.Timestamp(t) - pd.Timedelta(minutes=off):%Y-%m-%dT%H:%M:%S}+00:00"


def _curve(hr, day):
    """One-minute mean bpm across one civil day, as [["HH:MM", bpm], ...].

    Timestamps are naive local civil time throughout this codebase (see
    _clean), so normalising `day` and adding 24 hours is the whole boundary --
    no zone conversion here, and none wanted: the day this belongs to was
    already decided upstream.

    Today comes back partial, ending at the last sample the watch has synced,
    which is the honest answer for a day still in progress.
    """
    if hr is None or hr.empty or pd.isna(day):
        return None
    lo = pd.Timestamp(day).normalize()
    hi = lo + pd.Timedelta(hours=CURVE_DAY_H)
    w = hr[(hr["ts"] >= lo) & (hr["ts"] < hi)]
    if w.empty:
        return None
    # Flying west repeats a few hours of the clock. Bucket each zone's stretch
    # on its own and let the later one win, rather than averaging two different
    # hours into one that never happened.
    out = {}
    for _, g in w.groupby((w["off"] != w["off"].shift()).cumsum()):
        g = g.set_index("ts")["bpm"].resample(f"{CURVE_BUCKET_SEC}s").mean().dropna()
        out.update({t: int(round(b)) for t, b in g.items()})
    return [[t.strftime("%H:%M"), out[t]] for t in sorted(out)]


def _nadir(w):
    """Lowest heart rate during sleep, and when it arrived. `w` is that sleep's
    samples, from mx.on_night_clock().

    Not in metrics.py because nothing rendered it before. Time-to-nadir is the
    steadier alcohol signal: on a sober night the floor lands ~90 min after
    onset, and alcohol pushes it by hours without letting it go as low.

    Smoothed over 5 minutes first -- the raw 2 s stream has single-sample dips
    that would otherwise win every night and carry no information.
    """
    if w is None or w.empty:
        return None, None
    s = w.set_index("ts")["bpm"].resample("60s").mean().dropna()
    if s.empty:
        return None, None
    s = s.rolling(5, center=True, min_periods=2).mean()
    i = s.idxmin()
    return int(round(float(s.loc[i]))), i


def _stages(night):
    """Hypnogram segments as minute offsets from the session start.

    Offsets rather than timestamps: the chart only ever draws them relative to
    the night, and integers keep the payload a fifth of the size.
    """
    if not night or not night.get("stages"):
        return None
    t0 = pd.Timestamp(night["start"])
    return [{"t": s["type"],
             "a": int(round((pd.Timestamp(s["start"]) - t0).total_seconds() / 60)),
             "b": int(round((pd.Timestamp(s["end"]) - t0).total_seconds() / 60))}
            for s in night["stages"]]


def _daily_steps(con):
    """Steps arrive as per-minute intervals with a string `count`."""
    out = {}
    for p in ingest.load("steps", con):
        b = p.get("steps") or {}
        iv = b.get("interval") or {}
        if "startTime" not in iv:
            continue
        n = mx._f(b.get("count"))
        if n is None:
            continue
        d = mx.to_local(iv["startTime"], mx.offset_min(iv.get("startUtcOffset"))).date()
        out[d] = out.get(d, 0) + n
    return out


def _daily_workouts(con):
    """Workouts grouped by the civil day they started on -- same convention
    as _daily_steps, so a row's `workouts` lines up with its `steps`."""
    out = {}
    for w in mx.normalize_exercise(ingest.load("exercise", con)):
        d = w["start"].date()
        zones = w["zones"]
        out.setdefault(d, []).append({
            "type": w["type"],
            "start": w["start"].strftime("%H:%M"),
            "min": int(round(w["active_min"])),
            "cal": int(round(w["calories"])) if w["calories"] is not None else None,
            "avg_hr": int(round(w["avg_hr"])) if w["avg_hr"] is not None else None,
            "steps": int(round(w["steps"])) if w["steps"] is not None else None,
            "dist_m": round(w["distance_m"], 1) if w["distance_m"] is not None else None,
            "pace_s_per_m": round(w["pace_s_per_m"], 3) if w["pace_s_per_m"] is not None else None,
            "azm": int(round(w["azm"])) if w["azm"] is not None else None,
            # Minutes, rounded -- only worth sending if the session actually
            # spent time somewhere. None rather than a dict of zeros makes the
            # front end's "no zone data" fallback trivial to check for.
            "zones": ({k: round(v) for k, v in zones.items()} if any(zones.values()) else None),
        })
    return out


def _daily_naps(D):
    """Naps grouped by the civil day they started on -- the same convention as
    nap_minutes() and _daily_workouts(), so a row's `naps` lines up with the
    minutes already credited to its sleep debt.

    Each carries its own hypnogram in the same minute-offset form as `stages`,
    so the app draws a nap with the chart it draws a night with.
    """
    out = {}
    for n in mx.nap_sessions(D["nights_all"], D["nights"]):
        out.setdefault(n["start"].date(), []).append({
            "start": n["start"].strftime("%H:%M"),
            "end": n["end"].strftime("%H:%M"),
            "min": int(round(n["asleep"])),
            "in_bed": int(round(n["in_bed"])),
            "stages": _stages(n),
        })
    return out


def _hist(series, upto, days=None):
    """The trailing values in the baseline window, excluding the night itself."""
    days = days or cfg.BASELINE_DAYS
    lo = upto - pd.Timedelta(days=days)
    return [v for d, v in series.items()
            if lo <= pd.Timestamp(d) < upto and v is not None and not pd.isna(v)]


def _baseline(series, upto, days=None):
    """Trailing median over the baseline window, excluding the night itself.

    Median rather than mean: one 2am flight or one fever should not move the
    line every drinking night is measured against.
    """
    hist = _hist(series, upto, days)
    return float(np.median(hist)) if len(hist) >= 3 else None


def _skin_temp(con):
    """Overnight skin temperature: {night -> (nightly_c, baseline_c, sd_c)}.

    Multi-field (nightly / baseline / 30-day SD), so pulled straight off the
    raw points like deep_rmssd rather than through normalize_daily. Google
    already personalises the baseline and SD from the intra-night samples we
    don't get, so recovery_load uses theirs directly for this marker.
    """
    out = {}
    for p in ingest.load("daily-sleep-temperature-derivations", con):
        b = p.get("dailySleepTemperatureDerivations") or {}
        d = mx._civil_date(b.get("date"))
        nt = mx._f(b.get("nightlyTemperatureCelsius"))
        bt = mx._f(b.get("baselineTemperatureCelsius"))
        sd = mx._f(b.get("relativeNightlyStddev30dCelsius"))
        if d and nt is not None and bt is not None:
            out[pd.Timestamp(d)] = (nt, bt, sd)
    return out


def _spo2_bounds(con):
    """Overnight blood-oxygen floor + spread: {night -> (lower_pct, sd_pct)}.

    normalize_daily keeps only one field (the average, stored as `spo2`); the
    API also returns lowerBoundPercentage and standardDeviationPercentage on the
    same point. A low floor or wide spread is a breathing-disturbance signal.
    Either field can be missing for a night -- keep the row if at least one is.
    """
    out = {}
    for p in ingest.load("daily-oxygen-saturation", con):
        b = p.get("dailyOxygenSaturation") or {}
        d = mx._civil_date(b.get("date"))
        lo = mx._f(b.get("lowerBoundPercentage"))
        sd = mx._f(b.get("standardDeviationPercentage"))
        if d and (lo is not None or sd is not None):
            out[pd.Timestamp(d)] = (lo, sd)
    return out


def _curve_series(curve, day):
    """A stored hr_curve ([["HH:MM", bpm], ...] for civil day `day`) back to a
    1-minute bpm Series on naive local time."""
    day = pd.Timestamp(day).normalize()
    return pd.Series({day + pd.Timedelta(minutes=int(t[:2]) * 60 + int(t[3:5])): b
                      for t, b in (curve or []) if b is not None}, dtype=float)


def _off_mornings(since):
    """Mornings (nights-row dates) to leave out of Recovery Load's "normal":
    the morning after any evening with a logged drink or a "Sick tonight" tag.

    A 30-night median that includes those nights drifts toward them, and a
    drinking night then looks less unusual than it was. Backtested on the 43
    nights since drink logging began: separation of drinking from sober nights
    AUC 0.79 -> 0.83. Flagged nights are deliberately NOT dropped -- that
    feeds on itself (each flag raises "normal", which flags more) and on the
    same data flagged 20 of 34 sober nights.

    Empty without credentials or if a read fails; sick_nights may not exist
    yet (migration 004), which is the same as no sick nights."""
    _load_local_env()
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/").removesuffix("/rest/v1")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
    if not url or not key:
        return set()
    out = set()
    for table in ("drinks", "sick_nights"):
        try:
            rows = _request(url, key, f"/rest/v1/{table}?select=night"
                            f"&night=gte.{since - pd.Timedelta(days=1):%Y-%m-%d}", method="GET") or []
        except RuntimeError as e:
            print(f"warning: could not read {table} for baselines: {e}")
            continue
        out |= {pd.Timestamp(r["night"]) + pd.Timedelta(days=1) for r in rows}
    return out


def _offset_at(segments, t):
    """The offset in one row's utc_offsets that covers `t`, or None."""
    t = pd.Timestamp(t)
    best = None
    for a, _, off in segments or []:
        if best is None or pd.Timestamp(a) <= t:
            best = off
    return best


_HAS_OFFSETS = {}


def _has_offsets(url, key):
    """Is nights.utc_offsets there yet (migration 005)? PostgREST rejects a whole
    request that names a missing column, so asking first lets this code ship
    before the migration without stopping the hourly sync."""
    if url not in _HAS_OFFSETS:
        try:
            _request(url, key, "/rest/v1/nights?select=utc_offsets&limit=1", method="GET")
            _HAS_OFFSETS[url] = True
        except RuntimeError as e:
            if "utc_offsets" not in str(e):
                raise
            print("warning: nights.utc_offsets is missing -- run sql/migrations/005_utc_offsets.sql")
            _HAS_OFFSETS[url] = False
    return _HAS_OFFSETS[url]


def _stored_strain():
    """{date -> strain} for every day already in Supabase; see render.compute().
    Empty without credentials (local/demo runs). A failed read costs one run a
    few minutes of sleep need, which the next run puts back."""
    _load_local_env()
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/").removesuffix("/rest/v1")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
    if not url or not key:
        return {}
    try:
        rows = _request(url, key, "/rest/v1/nights?select=night,strain"
                                  "&strain=not.is.null&order=night.desc&limit=400", method="GET") or []
    except RuntimeError as e:
        print(f"warning: could not read stored strain: {e}")
        return {}
    return {pd.Timestamp(r["night"]): float(r["strain"]) for r in rows}


def _stored_history(since):
    """Overnight-HR series for nights already in Supabase, from `since` on:
    (minutes to nadir, nadir bpm, settle minutes), each {night -> value}.

    The hourly sync only holds ~5 days of raw heart-rate, so these baselines
    can't be rebuilt locally. Settle time is recomputed from the stored
    1-minute hr_curve -- the same buckets settle_minutes() sees on a fresh
    night -- joined with the previous day's curve for a sleep that began
    before midnight. Empty dicts without credentials (local/demo runs) or if
    the read fails: these only feed baselines, never worth a failed sync."""
    empty = ({}, {}, {})
    _load_local_env()
    url = (os.getenv("SUPABASE_URL") or "").rstrip("/").removesuffix("/rest/v1")
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or ""
    if not url or not key:
        return empty
    path = ("/rest/v1/nights?select=night,sleep_start,sleep_end,hr_nadir_at,hr_nadir_bpm,hr_curve"
            f"{',utc_offsets' if _has_offsets(url, key) else ''}"
            f"&night=gte.{since - pd.Timedelta(days=1):%Y-%m-%d}&order=night")
    try:
        rows = _request(url, key, path, method="GET") or []
    except RuntimeError as e:
        print(f"warning: could not read stored overnight-HR history: {e}")
        return empty
    curves = {pd.Timestamp(r["night"]): _curve_series(r["hr_curve"], r["night"])
              for r in rows if r.get("hr_curve")}
    mins, floor, settle = {}, {}, {}
    for r in rows:
        night = pd.Timestamp(r["night"])
        if night < since or not r.get("sleep_start"):
            continue
        if r.get("hr_nadir_at"):
            mins[night] = (pd.Timestamp(r["hr_nadir_at"])
                           - pd.Timestamp(r["sleep_start"])).total_seconds() / 60
        if r.get("hr_nadir_bpm") is not None:
            floor[night] = float(r["hr_nadir_bpm"])
        if r.get("sleep_end"):
            parts = [c for c in (curves.get(night - pd.Timedelta(days=1)), curves.get(night))
                     if c is not None and not c.empty]
            if parts:
                # The clock that row's curve was stored on. Rows from before
                # utc_offsets existed were all stored on PULSE_TZ.
                off = _offset_at(r.get("utc_offsets"), r["sleep_end"])
                v = mx.settle_minutes(pd.concat(parts).sort_index(),
                                      mx.to_local(r["sleep_start"], off),
                                      mx.to_local(r["sleep_end"], off))
                if v is not None:
                    settle[night] = v
    return mins, floor, settle


def build_rows(con=None):
    """Every night we can compute, shaped for the nights table."""
    own = con is None
    con = con if con is not None else ingest.db()
    try:
        D = render.compute(con, _stored_strain())
        steps = _daily_steps(con)
        workouts = _daily_workouts(con)
        naps = _daily_naps(D)
        spo2_f = cfg.DAILY_FIELDS["daily-oxygen-saturation"][1]
        spo2_df = mx.normalize_daily(
            ingest.load("daily-oxygen-saturation", con),
            cfg.DAILY_FIELDS["daily-oxygen-saturation"][0], spo2_f)
        rr_f = cfg.DAILY_FIELDS["daily-respiratory-rate"][1]
    finally:
        if own:
            con.close()

    m, hr = D["m"], D["hr"]
    spo2 = dict(zip(spo2_df["date"], spo2_df[spo2_f])) if not spo2_df.empty else {}
    rr = dict(zip(D["rr"]["date"], D["rr"][rr_f])) if not D["rr"].empty else {}
    hrv_map, rhr_map = D["hrv_map"], D["rhr_map"]

    # Raw-points pulls that don't go through normalize_daily: two extra fields on
    # the HRV payload (deep-sleep RMSSD, non-REM HR), the skin-temp triple, and
    # the SpO2 bounds. `con` is already closed if we own it.
    deep_rmssd, non_rem_hr, skin_temp, spo2_bnd = {}, {}, {}, {}
    con2 = ingest.db() if own else con
    try:
        for p in ingest.load("daily-heart-rate-variability", con2):
            b = p.get("dailyHeartRateVariability") or {}
            d = mx._civil_date(b.get("date"))
            if not d:
                continue
            d = pd.Timestamp(d)
            v = mx._f(b.get("deepSleepRootMeanSquareOfSuccessiveDifferencesMilliseconds"))
            if v is not None:
                deep_rmssd[d] = v
            nr = mx._f(b.get("nonRemHeartRateBeatsPerMinute"))
            if nr is not None:
                non_rem_hr[d] = nr
        skin_temp = _skin_temp(con2)
        spo2_bnd = _spo2_bounds(con2)
    finally:
        if own:
            con2.close()

    # main_sleeps() already picked one session per day; index it by the civil
    # date of its end so each row can carry its own hypnogram.
    by_night = {pd.Timestamp(n["end"]).normalize(): n for n in D["nights"]}

    # Pre-pass: the overnight HR nadir per night. Needed per row (the dot on the
    # hypnogram) and as a trailing series for hr_nadir_min_baseline -- the
    # personal normal for how long after sleep onset the floor lands.
    #
    # NOT fed into recovery_load: the backfill showed the smoothed global
    # minimum's *timing* has a ~83 min personal sigma and a ~120 min mean
    # night-to-night swing on real data -- the argmin of a near-flat overnight
    # trough is mostly noise. The direction (late = took longer to settle) is
    # right (it's Oura's Recovery Index input), but this needs a proper
    # settling-time detector, not a raw argmin, before it can carry weight.
    nadir = {}                          # night -> (bpm|None, at_ts|None, min_to|None)
    settle_series = {}                  # night -> minutes until HR settled near its floor
    for _, r in m.iterrows():
        night = pd.Timestamp(r["date"])
        start, end = r.get("start"), r.get("end")
        off = by_night[night]["off"] if night in by_night else 0
        w = mx.on_night_clock(hr, start, end, off)
        nb, na = _nadir(w)
        mtn = None
        if na is not None and not pd.isna(start):
            mtn = float((pd.Timestamp(na) - pd.Timestamp(start)).total_seconds() / 60)
        nadir[night] = (nb, na, mtn)
        if w is not None and not w.empty:
            v = mx.settle_minutes(w.set_index("ts")["bpm"].resample("60s").mean(), start, end)
            if v is not None:
                settle_series[night] = v
    nadir_min_series = {k: v[2] for k, v in nadir.items() if v[2] is not None}
    floor_series = {k: float(v[0]) for k, v in nadir.items() if v[0] is not None}
    # The hourly sync only holds ~5 days of heart-rate, so the local series
    # alone gave a "baseline" of 3 nights. Fill the rest of the window from
    # what earlier runs already stored; local values win where both exist.
    off = set()
    if nadir:
        since = min(nadir) - pd.Timedelta(days=cfg.BASELINE_DAYS)
        for local, stored in zip((nadir_min_series, floor_series, settle_series),
                                 _stored_history(since)):
            for k, v in stored.items():
                local.setdefault(k, v)
        off = _off_mornings(since)
    # Recovery Load's markers -- and the baselines the app shows next to
    # them -- compare against normal nights only (see _off_mornings).
    normal = lambda series: {k: v for k, v in series.items() if k not in off}  # noqa: E731
    hrv_n, deep_n, nonrem_n = normal(hrv_map), normal(deep_rmssd), normal(non_rem_hr)
    rr_n, floor_n, settle_n = normal(rr), normal(floor_series), normal(settle_series)

    rows = []
    for _, r in m.iterrows():
        night = pd.Timestamp(r["date"])
        night_obj = by_night.get(night)
        start, end = r.get("start"), r.get("end")
        nadir_bpm, nadir_at, _nadir_mtn = nadir[night]
        off = night_obj["off"] if night_obj else 0

        st = skin_temp.get(night)                       # (nightly, baseline, sd) | None
        sb = spo2_bnd.get(night)                        # (lower_pct, sd_pct) | None
        body_load = mx.recovery_load(
            hrv_map.get(night), _hist(hrv_n, night),
            non_rem_hr.get(night), _hist(nonrem_n, night),
            rr.get(night), _hist(rr_n, night),
            (st[0] - st[1]) if st else None,
            st[2] if st else None,
            hrv_deep=deep_rmssd.get(night),
            hrv_deep_hist=_hist(deep_n, night),
            hr_floor=floor_series.get(night), hr_floor_hist=_hist(floor_n, night),
            settle=settle_series.get(night), settle_hist=_hist(settle_n, night))

        rows.append({
            "night": night.strftime("%Y-%m-%d"),
            "hrv_rmssd": _clean(hrv_map.get(night)),
            "hrv_baseline": _clean(_baseline(hrv_map, night)),
            "hrv_deep_rmssd": _clean(deep_rmssd.get(night)),
            "hrv_deep_baseline": _clean(_baseline(deep_n, night)),
            "non_rem_hr": _clean(non_rem_hr.get(night)),
            "non_rem_hr_baseline": _clean(_baseline(nonrem_n, night)),
            "rhr": _clean(rhr_map.get(night)),
            "rhr_baseline": _clean(_baseline(rhr_map, night)),
            "resp_rate": _clean(rr.get(night)),
            "resp_rate_baseline": _clean(_baseline(rr_n, night)),
            "spo2": _clean(spo2.get(night)),
            "spo2_min": _clean(sb[0] if sb else None),
            "spo2_sd": _clean(sb[1] if sb else None),
            "skin_temp_c": _clean(st[0] if st else None),
            "skin_temp_baseline_c": _clean(st[1] if st else None),
            "body_load": _clean(body_load),
            "steps": _clean(steps.get(night.date())),
            "workouts": workouts.get(night.date()) or None,
            "naps": naps.get(night.date()) or None,
            "sleep_start": _instant(start, off),
            "sleep_end": _instant(end, off),
            "total_sleep_min": _clean(r.get("asleep")),
            "rem_min": _clean(r.get("rem")),
            "deep_min": _clean(r.get("deep")),
            "light_min": _clean(r.get("light")),
            "waso_min": _clean(r.get("awake")),
            "sleep_debt_min": _clean(r.get("debt")),
            "in_bed_min": _clean(r.get("in_bed")),
            "sleep_need_min": _clean(r.get("need")),
            "sleep_score": _clean(r.get("score")),
            "recovery": _clean(r.get("recovery")),
            "strain": _clean(r.get("strain")),
            "hrmax": _clean(D["hrmax"]),
            "zone_min": [int(round(_clean(r.get(f"z{i}")) or 0)) for i in range(1, 6)],
            "stages": _stages(night_obj),
            "hr_nadir_bpm": _clean(nadir_bpm),
            "hr_nadir_at": _instant(nadir_at, off),
            "hr_nadir_min_baseline": _clean(_baseline(nadir_min_series, night)),
            "hr_curve": _curve(hr, night),
            "utc_offsets": mx.zone_segments(hr[hr["day"] == night]),
        })
    # int columns in Postgres reject 374.5
    for row in rows:
        for k in ("total_sleep_min", "rem_min", "deep_min", "light_min",
                  "waso_min", "steps", "hr_nadir_bpm", "sleep_debt_min",
                  "in_bed_min", "sleep_need_min"):
            if row[k] is not None:
                row[k] = int(round(row[k]))
    return rows


# --------------------------------------------------------------------- push
def _require_timezone():
    """Refuse to write anything unless the zone was configured ON PURPOSE.

    metrics._tz() falls back to UTC with nothing but a warnings.warn(), which
    on a CI runner means a green tick over a database full of UTC-framed
    nights: evening activity filed on the next day, a "today" row that exists
    two hours before today does, and an hr_curve whose midnight is 7pm. It
    looks like plausible data, which is why it survived unnoticed.

    Explicit UTC is fine -- someone genuinely in UTC sets PULSE_TZ=UTC. What is
    never fine is *inferred* UTC, which is what a runner gives you when the
    secret is missing. So the test is whether PULSE_TZ was set, not what it
    resolved to.
    """
    if not cfg.TIMEZONE:
        raise SystemExit(
            "PULSE_TZ is not set -- refusing to push.\n"
            "  Without it every night is bucketed in UTC: evening activity lands on\n"
            "  the wrong day and the day chart's midnight is 7pm local.\n"
            "  CI    : add PULSE_TZ (e.g. America/Chicago) under\n"
            "          Settings -> Secrets and variables -> Actions\n"
            "  Local : python -m pulse setup, or PULSE_TZ=America/Chicago in .env")
    if mx._tz() is None:
        raise SystemExit(
            f"PULSE_TZ={cfg.TIMEZONE!r} is not a valid IANA zone -- refusing to push.\n"
            "  Use a name like America/Chicago, not an abbreviation or an offset.")


def push(rows=None, verbose=True):
    _require_timezone()
    url, key = _creds()
    rows = build_rows() if rows is None else rows
    if not rows:
        raise SystemExit("nothing to push -- run `python -m pulse sync` first")

    ok, msg = True, f"{len(rows)} nights"
    try:
        if not _has_offsets(url, key):
            rows = [{k: v for k, v in r.items() if k != "utc_offsets"} for r in rows]
        # merge-duplicates makes this an upsert on the night primary key.
        _request(url, key, "/rest/v1/nights", rows, "POST",
                 prefer="resolution=merge-duplicates,return=minimal")
        if verbose:
            span = f"{rows[0]['night']} .. {rows[-1]['night']}"
            print(f"pushed {len(rows)} nights  ({span})")
            curve = sum(1 for r in rows if r["hr_curve"])
            print(f"  {curve} with an hr curve, "
                  f"{sum(1 for r in rows if r['hrv_rmssd'] is not None)} with HRV")
    except Exception as e:                                  # noqa: BLE001
        ok, msg = False, str(e)[:400]
        raise
    finally:
        # The dead man's check the PWA reads. Written even on failure, so a
        # broken sync surfaces as a stale-and-failed banner rather than silence.
        try:
            _request(url, key, "/rest/v1/sync_state?id=eq.1",
                     {"last_sync_at": datetime.now(timezone.utc).isoformat(),
                      "last_ok": ok, "message": msg},
                     "PATCH", prefer="return=minimal")
        except Exception as e:                              # noqa: BLE001
            print(f"warning: could not update sync_state: {e}")
    return len(rows)
