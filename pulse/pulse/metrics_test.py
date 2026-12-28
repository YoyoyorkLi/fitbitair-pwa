"""Formula tests for metrics.py -- run with `python -m pulse test`.

These pin the *behaviour* the rebuild was for, not exact digits:

  - a short night cannot score high however clean it was (length multiplier)
  - a drinking night, which the old score rated ~76, now lands well below it
    (REM down + body not settled + short)
  - strain ignores sleep -- a hungover morning in bed is not training load
  - sleep debt rolls: it reaches zero when you sleep at need, and is capped

Constants live in config.py and METRICS.md; if you retune them, update the
loose bounds here to match the new intent, not the other way round.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import config as cfg
from . import metrics as mx

_T0 = pd.Timestamp("2026-09-05 23:30:00")


def _night(asleep, *, rem, deep, awake_segs=(), start=_T0, latency=8.0,
           light=None):
    """Build one normalize_sleep()-shaped night.

    awake_segs: list of wake-block lengths in minutes, placed after sleep onset.
    """
    light = asleep - rem - deep if light is None else light
    stages, t = [], start
    order = [("LIGHT", 20), ("DEEP", deep), ("LIGHT", max(light - 20, 1)),
             ("REM", rem)]
    for typ, mins in order:
        if mins <= 0:
            continue
        stages.append({"type": typ, "start": t, "end": t + pd.Timedelta(minutes=mins),
                       "mins": float(mins)})
        t = t + pd.Timedelta(minutes=mins)
    for w in awake_segs:
        stages.append({"type": "AWAKE", "start": t,
                       "end": t + pd.Timedelta(minutes=w), "mins": float(w)})
        t = t + pd.Timedelta(minutes=w)
    awake = float(sum(awake_segs))
    in_bed = asleep + awake + 8
    return {
        "start": start, "end": start + pd.Timedelta(minutes=in_bed),
        "stages": stages, "asleep": float(asleep), "in_bed": float(in_bed),
        "awake": awake, "latency": latency,
        "stage_min": {"REM": float(rem), "DEEP": float(deep),
                      "LIGHT": float(light), "AWAKE": awake},
    }


def _hr_day(day="2026-09-05", awake_bpm=70, sleep_bpm=70, sleep=("00:00", "07:00")):
    """A civil day of 1-min heart-rate samples: flat `awake_bpm`, except the
    sleep window at `sleep_bpm`."""
    lo = pd.Timestamp(day)
    rows = []
    s0 = pd.Timestamp(f"{day} {sleep[0]}")
    s1 = pd.Timestamp(f"{day} {sleep[1]}")
    for m in range(0, 24 * 60):
        t = lo + pd.Timedelta(minutes=m)
        rows.append((t, sleep_bpm if s0 <= t < s1 else awake_bpm))
    return pd.DataFrame(rows, columns=["ts", "bpm"]), (s0, s1)


# --------------------------------------------------------------------------- #
CASES = []


def case(fn):
    CASES.append(fn)
    return fn


@case
def short_night_cannot_score_high():
    """A flawless 5h night against a 7h need is capped near 0.71 of quality."""
    clean_full = _night(470, rem=105, deep=95, awake_segs=[1, 1])
    clean_short = _night(300, rem=68, deep=60, awake_segs=[1, 1])
    full = mx.sleep_score(clean_full, cfg.SLEEP_NEED_MIN)
    short = mx.sleep_score(clean_short, cfg.SLEEP_NEED_MIN)
    assert full[0] >= 85, f"clean full night should score high, got {full[0]}"
    assert short[0] <= 72, f"5h night must be capped, got {short[0]}"
    assert short[3] == round(300 / cfg.SLEEP_NEED_MIN, 3), short[3]
    # a 7h night is NOT docked for length
    seven = mx.sleep_score(_night(cfg.SLEEP_NEED_MIN, rem=98, deep=88, awake_segs=[1]),
                           cfg.SLEEP_NEED_MIN)
    assert seven[3] == 1.0, f"7h == need, multiplier should be 1.0, got {seven[3]}"


@case
def debt_lowers_a_flat_seven_hour_night():
    """A clean 7h night scores ~90 when caught up, but noticeably lower when
    you go in carrying sleep debt -- the score's target rises toward 8h."""
    base = pd.Timestamp("2026-08-20 23:15:00")
    clean7 = lambda s: _night(cfg.SLEEP_NEED_MIN, rem=98, deep=88, awake_segs=[1], start=s)

    caught_up = [clean7(base + pd.Timedelta(days=i)) for i in range(12)]
    sf_ok = mx.sleep_series(caught_up, {}, None, None, None)
    assert sf_ok["debt"].iloc[-1] < 30, sf_ok["debt"].iloc[-1]
    assert sf_ok["score"].iloc[-1] >= 85, sf_ok["score"].iloc[-1]
    assert sf_ok["score_target"].iloc[-1] <= cfg.SLEEP_NEED_MIN + 15

    # a rough week: 5.5h nightly, then the SAME clean 7h night on top
    rough = [_night(330, rem=70, deep=70, awake_segs=[1], start=base + pd.Timedelta(days=i))
             for i in range(11)]
    rough.append(clean7(base + pd.Timedelta(days=11)))
    sf_tired = mx.sleep_series(rough, {}, None, None, None)
    assert sf_tired["debt"].iloc[-2] > 120, sf_tired["debt"].iloc[-2]
    assert sf_tired["score_target"].iloc[-1] > cfg.SLEEP_NEED_MIN + 40
    assert sf_tired["score"].iloc[-1] <= sf_ok["score"].iloc[-1] - 8, \
        (sf_tired["score"].iloc[-1], sf_ok["score"].iloc[-1])
    # ...and sleeping 8h+ that same tired night claws most of it back
    rough8 = rough[:-1] + [_night(500, rem=115, deep=95, awake_segs=[1],
                                  start=base + pd.Timedelta(days=11))]
    sf_long = mx.sleep_series(rough8, {}, None, None, None)
    assert sf_long["score"].iloc[-1] >= sf_tired["score"].iloc[-1] + 6


@case
def drinking_night_scores_far_below_seventy_six():
    """The night that motivated the rebuild: ~5h, REM suppressed, body not
    settled. Old additive score ~76; new score should be well under 60."""
    rem_base, deep_base = 100.0, 75.0
    # HRV history flat ~68, then tonight 46 (-1.5 sd-ish); RHR history ~52, tonight 60
    hrv_hist = [68.0, 70.0, 66.0, 69.0, 67.0, 71.0, 68.0]
    rhr_hist = [52.0, 51.0, 53.0, 52.0, 52.0, 51.0, 53.0]
    settled, sparts = mx._sleep_settled(46.0, hrv_hist, 60.0, rhr_hist)
    assert settled is not None and settled < 0.35, settled
    night = _night(305, rem=58, deep=78, awake_segs=[6, 8, 5], latency=6.0)
    score, parts, quality, _ = mx.sleep_score(
        night, cfg.SLEEP_NEED_MIN, timing_dev=15.0,
        rem_base=rem_base, deep_base=deep_base,
        settled=settled, settled_parts=sparts)
    assert score < 60, f"drinking night should be well under 60, got {score}"
    assert score < 45 or quality < 55, (score, quality)
    # deep-sleep inflation must not pay: 78 vs base 75 -> full credit, never a bonus
    assert parts["Deep sleep"][1] <= parts["Deep sleep"][0] + 1e-6


@case
def strain_excludes_sleep():
    """Same elevated heart rate all day: counted awake it is real load; the
    overnight portion must not add to strain."""
    df, (s0, s1) = _hr_day(awake_bpm=78, sleep_bpm=72)   # a hungover-ish day
    ts = df["ts"].to_numpy()
    asleep = (ts >= np.datetime64(s0)) & (ts < np.datetime64(s1))
    strain_all, trimp_all, _ = mx.day_strain(df, 52.0, 190.0, asleep=None)
    strain_wake, trimp_wake, _ = mx.day_strain(df, 52.0, 190.0, asleep=asleep)
    assert strain_wake < strain_all, (strain_wake, strain_all)
    # the ~7h overnight window is roughly a fifth of the day's load, gone
    assert trimp_wake < 0.85 * trimp_all, (trimp_wake, trimp_all)
    # a genuinely sedentary waking day (HR ~60, near rest) stays low
    rdf, (rs0, rs1) = _hr_day(awake_bpm=60, sleep_bpm=54)
    rts = rdf["ts"].to_numpy()
    rasleep = (rts >= np.datetime64(rs0)) & (rts < np.datetime64(rs1))
    rest, _, _ = mx.day_strain(rdf, 52.0, 190.0, asleep=rasleep)
    assert rest < 7.0, f"sedentary day strain should be low, got {rest}"


@case
def strain_zone_minutes_still_span_the_day():
    df, (s0, s1) = _hr_day(awake_bpm=95, sleep_bpm=60)
    ts = df["ts"].to_numpy()
    asleep = (ts >= np.datetime64(s0)) & (ts < np.datetime64(s1))
    _, _, zmin = mx.day_strain(df, 52.0, 190.0, asleep=asleep)
    assert 1400 <= sum(zmin) <= 1440, sum(zmin)   # time-in-zone is still 24h


@case
def sleep_debt_rolls_and_caps():
    need = np.full(30, float(cfg.SLEEP_NEED_MIN))
    # 5 short nights (-120 each), then sleep exactly at need
    asleep = need.copy()
    asleep[:5] = cfg.SLEEP_NEED_MIN - 120
    debt = mx._sleep_debt(need, asleep)
    assert debt[4] > 200, f"debt should build over the short stretch, got {debt[4]}"
    assert debt[-1] == 0.0, f"debt must reach zero once at need, got {debt[-1]}"
    assert (debt <= cfg.SLEEP_DEBT_CAP_MIN + 1e-9).all()
    # chronic 2h under -> pinned near the cap, never above it
    chronic = mx._sleep_debt(need, need - 120)
    assert chronic[-1] == cfg.SLEEP_DEBT_CAP_MIN, chronic[-1]
    # One long weekend night can't wipe out a week of short ones: credit per
    # night is capped. Five nights 1h short, then a 10h night -> still in debt.
    wk = need[:6].copy(); wk[:5] -= 60; wk[5] = 600
    assert mx._sleep_debt(need[:6], wk)[-1] > 60, mx._sleep_debt(need[:6], wk)


@case
def long_nights_do_not_bank_against_later_short_ones():
    """Extra sleep repays debt you have. With none, it is worth nothing."""
    need = np.full(8, float(cfg.SLEEP_NEED_MIN))
    asleep = need.copy()
    asleep[:7] = 600                                # a week of 10 h nights...
    asleep[7] = need[7] - 60                        # ...then one an hour short
    assert mx._sleep_debt(need, asleep)[-1] == 60.0, mx._sleep_debt(need, asleep)
    # with debt standing, the same long night does repay, and never past zero
    owes = need[:3].copy(); owes[0] -= 60; owes[1] = 600; owes[2] = 600
    d = mx._sleep_debt(need[:3], owes)
    assert d[0] == 60.0 and 0 < d[1] < 30.0 and d[2] == 0.0, d


@case
def debt_does_not_depend_on_how_much_history_is_loaded():
    """The hourly sync sees ~35 nights, a repair sees them all. Same answer."""
    rng = np.random.default_rng(3)
    asleep = rng.normal(cfg.SLEEP_NEED_MIN, 70, 90)
    need = np.full(90, float(cfg.SLEEP_NEED_MIN))
    full = mx._sleep_debt(need, asleep)
    late = mx._sleep_debt(need[55:], asleep[55:])
    assert np.allclose(full[55 + cfg.SLEEP_DEBT_WINDOW:], late[cfg.SLEEP_DEBT_WINDOW:])


@case
def a_night_under_three_hours_is_still_owed():
    """2.5 h before a flight: no score, but the shortfall lands in full, the next
    night carries it, and an afternoon nap that day still counts at half."""
    base = pd.Timestamp("2026-08-20 23:15:00")
    nights = [_night(cfg.SLEEP_NEED_MIN, rem=98, deep=88, awake_segs=[1],
                     start=base + pd.Timedelta(days=i)) for i in range(8)]
    lost = nights.pop(5)
    day = lost["end"].normalize()
    stub = _night(150, rem=20, deep=40, awake_segs=[], start=day + pd.Timedelta(hours=3.8))
    nap = _night(60, rem=5, deep=10, awake_segs=[], start=day + pd.Timedelta(hours=14))
    every = nights + [stub, nap]
    mains = mx.main_sleeps(every)
    assert mx.short_nights(every, mains) == {day: 150.0}
    assert mx.nap_minutes(every, mains) == {day: 60.0}, "counted once, not twice"
    led = mx.debt_ledger(mains, {}, mx.nap_credit(every, mains), mx.short_nights(every, mains))
    want = cfg.SLEEP_NEED_MIN - 150 - 60 * cfg.NAP_DEBT_CREDIT
    assert led["debt"][day] == want, (led["debt"][day], want)
    sf = mx.sleep_series(mains, {}, None, None, mx.nap_credit(every, mains),
                         mx.short_nights(every, mains))
    assert day not in set(sf["date"]), "still no score for it"
    nxt = sf[sf["date"] == day + pd.Timedelta(days=1)].iloc[0]
    assert nxt["score_target"] > cfg.SLEEP_NEED_MIN + 60, nxt["score_target"]
    # a lone afternoon nap on a day with no recorded night is not a night
    only_nap = nights + [nap]
    assert mx.short_nights(only_nap, mx.main_sleeps(only_nap)) == {}


@case
def strain_ceiling_scales_with_recovery():
    assert mx.strain_ceiling(25) < mx.strain_ceiling(60) < mx.strain_ceiling(95)
    assert 7 <= mx.strain_ceiling(30) <= 10
    assert 13 <= mx.strain_ceiling(100) <= 17
    # an elevated / high recovery load hard-caps the ceiling
    assert mx.strain_ceiling(95, 1) == 11.0
    assert mx.strain_ceiling(95, 2) == 8.0
    assert mx.strain_ceiling(20, 1) == mx.strain_ceiling(20)   # already under the cap


@case
def recovery_load_composite():
    hrv_h = [58, 62, 55, 60, 64, 57, 61, 59, 63, 56] * 3
    rhr_h = [52, 55, 51, 54, 53, 52, 56, 53, 51, 54] * 3
    rr_h = [15.0, 15.6, 14.7, 15.3, 15.1, 14.9, 15.4, 15.2, 14.8, 15.5] * 3

    calm = mx.recovery_load(60, hrv_h, 53, rhr_h, 15.2, rr_h,
                            temp_delta=0.06, temp_sd=0.45)
    assert calm is not None and mx.load_state(calm) == 0, calm

    fever = mx.recovery_load(60, hrv_h, 53, rhr_h, 15.2, rr_h,
                             temp_delta=0.95, temp_sd=0.45)          # ~ +2 SD, alone
    assert mx.load_state(fever) == 2, fever

    rough = mx.recovery_load(55, hrv_h, 55, rhr_h, 15.4, rr_h,       # each mildly off
                             temp_delta=0.22, temp_sd=0.45)
    assert mx.load_state(rough) == 1, rough

    wobble = mx.recovery_load(60, hrv_h, 54.5, rhr_h, 15.2, rr_h,    # RHR +1.5 < 2 floor
                              temp_delta=0.05, temp_sd=0.45)
    assert mx.load_state(wobble) == 0, wobble

    assert mx.recovery_load(60, [60, 61], 53, [53], 15, [15]) is None   # no baseline

    no_temp = mx.recovery_load(44, hrv_h, 58, rhr_h, 16.4, rr_h)        # 3 markers, all off
    assert no_temp is not None and mx.load_state(no_temp) == 2, no_temp

    # Fever override is skin-temp ONLY: a lone +1 br/min breathing blip (~1.5 sd
    # on a tight history) must NOT reach "elevated" by itself. An unrestricted
    # max(d)/2 flagged real, ordinary nights this way in the backfill.
    tight_rr = [14.9, 15.0, 15.1, 15.0, 14.95, 15.05, 15.0, 14.9, 15.1, 15.0] * 3
    rr_blip = mx.recovery_load(60, hrv_h, 53, rhr_h, 16.0, tight_rr)
    assert mx.load_state(rr_blip) == 0, rr_blip


@case
def recovery_load_deep_lens():
    """The deep-sleep RMSSD, once it has a baseline, drives the HRV marker in
    place of the all-night average -- with a wider floor for its noisier signal.
    """
    hrv_h = [58, 62, 55, 60, 64, 57, 61, 59, 63, 56] * 3          # avg HRV history
    deep_h = [40, 44, 38, 42, 46, 39, 43, 41, 45, 37] * 3         # deep RMSSD history
    rhr_h = [52, 55, 51, 54, 53, 52, 56, 53, 51, 54] * 3
    rr_h = [15.0, 15.6, 14.7, 15.3, 15.1, 14.9, 15.4, 15.2, 14.8, 15.5] * 3

    # All-night HRV normal for the night (~60 ~ its median), but deep RMSSD is
    # down (34 vs its ~41 median, ~2 sd) -- the deep lens carries the load up.
    dv = mx.recovery_load(60, hrv_h, 53, rhr_h, 15.2, rr_h,
                          hrv_deep=34.0, hrv_deep_hist=deep_h)
    flat = mx.recovery_load(60, hrv_h, 53, rhr_h, 15.2, rr_h,
                            hrv_deep=41.0, hrv_deep_hist=deep_h)
    assert mx.load_state(dv) >= 1, dv
    assert mx.load_state(flat) == 0, flat

    # Deep RMSSD ABOVE its baseline (a good night) never adds -- bad direction
    # only, same as every other marker.
    high = mx.recovery_load(60, hrv_h, 53, rhr_h, 15.2, rr_h,
                            hrv_deep=60.0, hrv_deep_hist=deep_h)
    assert high == 0.0, high

    # No deep baseline yet -> silently falls back to the all-night average, so
    # the number is identical to passing no deep lens at all.
    fb = mx.recovery_load(48, hrv_h, 53, rhr_h, 15.2, rr_h,
                          hrv_deep=32.0, hrv_deep_hist=[32, 33])
    base = mx.recovery_load(48, hrv_h, 53, rhr_h, 15.2, rr_h)
    assert fb == base, (fb, base)


@case
def recovery_load_catches_a_sick_night_with_no_fever():
    """The Oct 19 2026 allergy night: no drinks, no fever, breathing rate
    actually DOWN -- but deep HRV ~68% of normal and heart rate up all night
    (non-REM 67 vs 62, floor 63 vs 58, settled late). All-day resting HR
    barely moved, which is why the old marker scored it settled at 0.40."""
    deep_h = [48, 62, 40, 55, 35, 47, 58, 42, 50, 38] * 3
    nonrem_h = [62, 58, 66, 61, 63, 57, 64, 60, 65, 62] * 3
    floor_h = [58, 55, 61, 57, 59, 54, 60, 56, 62, 58] * 3
    settle_h = [96, 40, 180, 110, 70, 230, 85, 130, 60, 150] * 3
    rr_h = [15.4, 15.0, 15.8, 15.3, 15.6, 15.1, 15.5, 15.2, 15.7, 15.4] * 3
    sick = mx.recovery_load(36.6, [], 67, nonrem_h, 14.4, rr_h,
                            temp_delta=-0.38, temp_sd=0.45,
                            hrv_deep=32.75, hrv_deep_hist=deep_h,
                            hr_floor=63, hr_floor_hist=floor_h,
                            settle=130, settle_hist=settle_h)
    assert mx.load_state(sick) >= 1, sick

    # Same night with sleep HR normal: the HRV drop alone stays settled --
    # one marker off is still noise.
    hrv_only = mx.recovery_load(36.6, [], 62, nonrem_h, 14.4, rr_h,
                                hrv_deep=32.75, hrv_deep_hist=deep_h,
                                hr_floor=58, hr_floor_hist=floor_h,
                                settle=96, settle_hist=settle_h)
    assert mx.load_state(hrv_only) == 0, hrv_only

    # The HR marker is the mean of its two lenses: floor up alone is half.
    one = mx.recovery_load(60, [60] * 30, 62, nonrem_h, 15.4, rr_h, hr_floor=64, hr_floor_hist=floor_h)
    both = mx.recovery_load(60, [60] * 30, 68, nonrem_h, 15.4, rr_h, hr_floor=64, hr_floor_hist=floor_h)
    assert 0 < one < both, (one, both)


@case
def settle_minutes_finds_when_hr_reaches_its_floor():
    t0 = pd.Timestamp("2026-10-19 01:42")
    idx = pd.date_range(t0, periods=480, freq="60s")
    # 75 bpm falling linearly to 55 over the first 120 min, then flat.
    bpm = pd.Series([max(55.0, 75 - 20 * i / 120) for i in range(480)], index=idx)
    s = mx.settle_minutes(bpm, t0, idx[-1])
    assert 95 <= s <= 125, s                     # within 3 bpm of 55 from ~102 min
    assert mx.settle_minutes(bpm.iloc[:30], t0, idx[29]) is None   # under an hour


@case
def only_fitbit_readings_are_kept():
    """iPhone (Apple Health) points are dropped; Fitbit and source-less ones stay."""
    from . import ingest
    fit = {"dataSource": {"platform": "FITBIT"}, "steps": {"count": "10"}}
    phone = {"dataSource": {"platform": "HEALTH_KIT"}, "steps": {"count": "10"}}
    bare = {"steps": {"count": "10"}}
    assert [ingest._from_tracker(p) for p in (fit, phone, bare)] == [True, False, True]


@case
def nap_sessions_are_what_main_sleeps_rejects():
    """The naps push.py stores for the app are exactly the sessions main_sleeps()
    rejects and nap_minutes() sums -- one definition, so what the app draws is
    what debt was credited for. A wake-up blip under 10 min is neither."""
    from . import push

    night = _night(420, rem=95, deep=75, awake_segs=[1], start=pd.Timestamp("2026-08-20 23:15:00"))
    day = night["end"].normalize()
    nap = _night(100, rem=8, deep=20, awake_segs=[], start=day + pd.Timedelta(hours=14))
    blip = _night(8, rem=0, deep=0, awake_segs=[], start=day + pd.Timedelta(hours=18))
    nights_all = [night, nap, blip]
    mains = mx.main_sleeps(nights_all)

    assert mains == [night], "the 420-min night is the only main sleep"
    assert mx.nap_sessions(nights_all, mains) == [nap], "the blip is dropped, the nap kept"
    assert mx.nap_minutes(nights_all, mains) == {day: 100.0}

    stored = push._daily_naps({"nights_all": nights_all, "nights": mains})
    assert list(stored) == [day.date()], stored.keys()
    (one,) = stored[day.date()]
    assert one["start"] == "14:00" and one["min"] == 100, one
    assert one["stages"][0]["a"] == 0 and one["stages"][-1]["b"] > one["stages"][0]["b"], one["stages"]


@case
def duplicate_workouts_collapse_to_one():
    """The same run sent twice becomes one row -- the copy with zone data --
    while two back-to-back runs (a real interval session) both survive."""
    def ex(typ, start, end, *, peak=None):
        hrz = {"peakTime": f"{peak * 60}s"} if peak else {}
        return {"exercise": {
            "exerciseType": typ,
            "interval": {"startTime": start, "endTime": end},
            "metricsSummary": {"heartRateZoneDurations": hrz}}}

    pts = [
        ex("RUNNING", "2026-10-09T21:36:00Z", "2026-10-09T22:35:00Z"),            # 59 min, no zones
        ex("RUNNING", "2026-10-09T21:36:00Z", "2026-10-09T22:32:00Z", peak=55),   # 56 min, zones
        ex("WALKING", "2026-10-09T21:40:00Z", "2026-10-09T22:00:00Z"),            # other type: kept
        ex("RUNNING", "2026-10-06T19:15:00Z", "2026-10-06T19:26:00Z"),
        ex("RUNNING", "2026-10-06T19:26:00Z", "2026-10-06T19:40:00Z"),            # touches, no overlap
    ]
    out = mx.normalize_exercise(pts)
    runs_oct9 = [w for w in out if w["type"] == "RUNNING" and w["start"].day == 9]
    assert len(runs_oct9) == 1, runs_oct9
    assert runs_oct9[0]["zones"]["peak"] == 55, runs_oct9[0]
    assert sum(w["type"] == "WALKING" for w in out) == 1
    assert sum(w["type"] == "RUNNING" and w["start"].day == 6 for w in out) == 2
    assert [w["start"] for w in out] == sorted(w["start"] for w in out)


def _nap_fixture():
    """16 slightly-short nights and one 100-min nap on the afternoon of night 10."""
    base = pd.Timestamp("2026-08-20 23:15:00")
    nights_all, mains = [], []
    for i in range(16):
        n = _night(395, rem=95, deep=75, awake_segs=[1], start=base + pd.Timedelta(days=i))  # ~25 min short
        nights_all.append(n)
        mains.append(n)
        if i == 10:
            nights_all.append(_night(100, rem=8, deep=20, awake_segs=[],
                                     start=n["end"].normalize() + pd.Timedelta(hours=14)))
    return nights_all, mains


@case
def naps_count_toward_debt_and_nothing_else():
    """Sleep debt is the ONE place a nap counts. It lowers debt (on the nap's day
    and the days after). The night's own asleep minutes, the score of the night it
    follows and recovery's sleep term (perf) are exactly what they would be with no
    nap. The one knock-on: the score's duration target is need plus a slice of the
    debt carried IN, so a nap that pays debt down relaxes that target for the
    nights AFTER it -- it can raise their score, never lower it."""
    nights_all, mains = _nap_fixture()
    assert cfg.NAPS_COUNT_TOWARD_DEBT is True
    naps = mx.nap_credit(nights_all, mains)
    assert naps.get(mains[10]["end"].normalize()) == 100.0 * cfg.NAP_DEBT_CREDIT, naps

    no_nap = mx.sleep_series(mains, {}, None, None, None)
    with_nap = mx.sleep_series(mains, {}, None, None, naps)

    assert with_nap["debt"].iloc[10] < no_nap["debt"].iloc[10] - 30 * cfg.NAP_DEBT_CREDIT, "the nap pays down debt"
    assert with_nap["debt"].iloc[13] < no_nap["debt"].iloc[13], "and keeps doing so afterwards"

    assert (with_nap["asleep"] == no_nap["asleep"]).all(), "the night's duration never includes a nap"
    assert (with_nap["score"].iloc[:11] == no_nap["score"].iloc[:11]).all(), "the nap night's own score is untouched"
    assert (with_nap["score"].iloc[11:] >= no_nap["score"].iloc[11:]).all(), "later targets only relax"
    assert (with_nap["perf"] == no_nap["perf"]).all(), "recovery's sleep term reads the main sleep alone"
    assert with_nap["asleep_total"].iloc[10] == no_nap["asleep"].iloc[10] + 100 * cfg.NAP_DEBT_CREDIT, "asleep_total is what debt reads"


@case
def naps_can_be_kept_out_of_debt_too():
    """cfg.NAPS_COUNT_TOWARD_DEBT is the switch: off, nap_credit() returns nothing
    and debt is exactly what it would be had the nap never happened. The nap is
    still found by nap_sessions()/nap_minutes(), so the app can still show it."""
    nights_all, mains = _nap_fixture()
    cfg.NAPS_COUNT_TOWARD_DEBT = False
    try:
        assert mx.nap_credit(nights_all, mains) == {}
        assert mx.nap_minutes(nights_all, mains), "the nap is still a nap -- only its credit is withheld"
        fed = mx.sleep_series(mains, {}, None, None, mx.nap_credit(nights_all, mains))
        never = mx.sleep_series(mains, {}, None, None, None)
        assert (fed["debt"] == never["debt"]).all()
        assert (fed["asleep_total"] == fed["asleep"]).all()
    finally:
        cfg.NAPS_COUNT_TOWARD_DEBT = True


@case
def sleep_series_end_to_end():
    nights = []
    base = pd.Timestamp("2026-08-20 23:15:00")
    for i in range(20):
        start = base + pd.Timedelta(days=i)
        drinking = i in (7, 14)
        nights.append(_night(
            300 if drinking else 455,
            rem=55 if drinking else 100,
            deep=80 if drinking else 78,
            awake_segs=[6, 7] if drinking else [1],
            start=start))
    strain_map = {}
    hrv_map, rhr_map = {}, {}
    for i, n in enumerate(nights):
        d = n["end"].normalize()
        hrv_map[d] = 45.0 if i in (7, 14) else 68.0 + (i % 3)
        rhr_map[d] = 60.0 if i in (7, 14) else 52.0
    sf = mx.sleep_series(nights, strain_map, hrv_map, rhr_map)
    assert len(sf) == 20
    assert (sf["need"] == cfg.SLEEP_NEED_MIN).all(), "flat need with no hard days"
    assert sf["debt"].iloc[-1] >= 0
    drink_scores = sf["score"].iloc[[7, 14]].to_numpy()
    calm_scores = sf["score"].drop(index=[7, 14]).to_numpy()
    assert drink_scores.max() < calm_scores.mean() - 15, (drink_scores, calm_scores.mean())


def _hr_pt(utc, off, bpm=60):
    return {"heartRate": {"sampleTime": {"physicalTime": utc, "utcOffset": off},
                          "beatsPerMinute": str(bpm)}}


def _hr_span(a, b, off, bpm=60, step="60s"):
    return [_hr_pt(f"{t:%Y-%m-%dT%H:%M:%SZ}", off, bpm)
            for t in pd.date_range(a, b, freq=step, inclusive="left")]


@case
def times_follow_google_stamps_not_home():
    """The real San Jose night of Dec 26 2026: 1:00 AM to 9:31 AM there, which
    PULSE_TZ=America/Chicago showed as 3:00 to 11:31."""
    iv = {"startTime": "2026-12-26T09:00:00Z", "startUtcOffset": "-28800s",
          "endTime": "2026-12-26T17:31:00Z", "endUtcOffset": "-28800s"}
    n, = mx.normalize_sleep([{"sleep": {"interval": iv, "stages": [
        {"type": "LIGHT", "startTime": iv["startTime"], "endTime": iv["endTime"]}]}}])
    assert (str(n["start"]), str(n["end"])) == ("2026-12-26 01:00:00", "2026-12-26 09:31:00"), n
    assert str(n["stages"][0]["start"]) == "2026-12-26 01:00:00"
    w, = mx.normalize_exercise([{"exercise": {"exerciseType": "WALKING", "interval": {
        "startTime": "2026-12-24T03:35:06Z", "startUtcOffset": "-28800s",
        "endTime": "2026-12-24T04:22:36Z", "endUtcOffset": "-28800s"}}}])
    assert str(w["start"]) == "2026-12-23 19:35:06", w["start"]
    # half-hour zones, and east of Greenwich
    hr = mx.normalize_hr([_hr_pt("2026-12-26T20:00:00Z", "19800s")])
    assert str(hr["ts"][0]) == "2026-12-27 01:30:00", hr


@case
def a_point_without_a_stamp_falls_back_to_home():
    was, cfg.TIMEZONE = cfg.TIMEZONE, "America/Chicago"
    try:
        hr = mx.normalize_hr([{"heartRate": {"sampleTime": {
            "physicalTime": "2026-12-26T09:00:00Z"}, "beatsPerMinute": "60"}}])
        assert str(hr["ts"][0]) == "2026-12-26 03:00:00", hr
        assert hr["off"][0] == -360
    finally:
        cfg.TIMEZONE = was


@case
def a_travel_day_loses_no_load():
    """Flying west repeats two hours of the clock. Both passes are real waking
    time, and strain has to count both."""
    same = _hr_span("2026-12-20 15:00", "2026-12-20 23:00", "-21600s", 120)
    trip = (_hr_span("2026-12-20 15:00", "2026-12-20 19:00", "-21600s", 120)
            + _hr_span("2026-12-20 19:00", "2026-12-20 23:00", "-28800s", 120))
    a = mx.day_strain(mx.normalize_hr(same), 55, 190)
    hr = mx.normalize_hr(trip)
    assert mx.day_strain(hr, 55, 190) == a
    assert [s[2] for s in mx.zone_segments(hr)] == [-360, -480]


@case
def the_curve_keeps_the_later_pass_of_a_repeated_hour():
    from . import push
    hr = mx.normalize_hr(_hr_span("2026-12-20 18:00", "2026-12-20 20:00", "-21600s", 60)
                         + _hr_span("2026-12-20 20:00", "2026-12-20 22:00", "-28800s", 100))
    c = dict(push._curve(hr, "2026-12-20"))
    assert c["12:30"] == 100 and c["13:59"] == 100, c     # not 80, the mix
    assert len(c) == 120


@case
def a_red_eye_keeps_its_length():
    iv = {"startTime": "2027-01-10T08:00:00Z", "startUtcOffset": "-28800s",
          "endTime": "2027-01-10T14:00:00Z", "endUtcOffset": "-21600s"}
    n, = mx.normalize_sleep([{"sleep": {"interval": iv, "stages": [
        {"type": "LIGHT", "startTime": iv["startTime"], "endTime": iv["endTime"]}]}}])
    assert n["in_bed"] == 360 and str(n["end"]) == "2027-01-10 08:00:00", n
    hr = mx.normalize_hr(_hr_span("2027-01-10 07:00", "2027-01-10 11:00", "-28800s")
                         + _hr_span("2027-01-10 11:00", "2027-01-10 15:00", "-21600s"))
    w = mx.on_night_clock(hr, n["start"], n["end"], n["off"])
    assert len(w) == 361 and w["ts"].is_monotonic_increasing, len(w)
    from . import push
    assert push._instant(n["start"], n["off"]) == "2027-01-10T08:00:00+00:00"


def run():
    failed = 0
    for fn in CASES:
        try:
            fn()
            print(f"  ok    {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {fn.__name__}: {e}")
        except Exception as e:                       # noqa: BLE001
            failed += 1
            print(f"  ERROR {fn.__name__}: {type(e).__name__}: {e}")
    print(f"\n  {len(CASES) - failed}/{len(CASES)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(run())
