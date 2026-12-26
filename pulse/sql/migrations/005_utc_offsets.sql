-- Pulse migration 005 — time zones
-- =============================================================================
-- Run ONCE:  Supabase dashboard → SQL Editor → New query → paste this whole
-- file → Run.
--
-- Safe to run NOW, before the code ships: the new column sits NULL until
-- push.py fills it, and nothing that exists today reads it. Safe to re-run:
-- every statement is idempotent. No existing row is rewritten; no downtime.
--
-- What it does:
--   1. adds one nullable jsonb column, utc_offsets, to public.nights
--   2. appends it to the public.night_summary view the PWA selects "*" from
--
-- Why: everything was read on PULSE_TZ (Chicago) wherever you were, so a 1:00 AM
-- bedtime in San Jose showed as 3:00 AM. Google stamps each heart-rate sample
-- with the local offset it was recorded at; this keeps those per day, so past
-- nights stay on the clock you lived them on.
--
-- After the code is live: Actions → sync → Run workflow, days = the number of
-- days since you left home, to recompute the rows written on the old clock.
-- =============================================================================


-- 1. new column ---------------------------------------------------------------
alter table public.nights
  add column if not exists utc_offsets jsonb;

comment on column public.nights.utc_offsets is
  'Where the clock stood this civil day: [[from, to, minutes east of UTC], ...], '
  'UTC instants, one entry per zone. E.g. '
  '[["2026-12-26T08:00:03Z","2026-12-27T07:59:58Z",-480]]. Null on rows from '
  'before migration 005, which are all on PULSE_TZ.';


-- 2. rebuild the read view ----------------------------------------------------
-- CREATE OR REPLACE keeps the grants and only APPENDS columns, so the block
-- below is the migration-003 view verbatim with `n.utc_offsets` added at the
-- end. security_invoker MUST stay on the statement or the view hands every row
-- to anon.
create or replace view public.night_summary with (security_invoker = true) as
select
  coalesce(n.night, d.night + 1) as night,
  coalesce(d.drinks, 0)      as drinks,
  coalesce(d.std_drinks, 0)  as std_drinks,
  d.first_drink,
  d.last_drink,

  n.hrv_rmssd, n.hrv_baseline, n.hrv_deep_rmssd,
  case when n.hrv_baseline > 0
       then round(100.0 * n.hrv_rmssd / n.hrv_baseline, 1) end as hrv_pct_baseline,

  n.rhr, n.rhr_baseline,
  n.rhr - n.rhr_baseline as rhr_delta,
  n.resp_rate, n.spo2, n.steps,

  n.sleep_start, n.sleep_end,
  n.total_sleep_min, n.rem_min, n.deep_min, n.light_min, n.waso_min,
  n.in_bed_min, n.sleep_need_min, n.sleep_debt_min, n.sleep_score,

  n.recovery, n.strain, n.hrmax, n.zone_min, n.stages,

  n.hr_nadir_bpm, n.hr_nadir_at,
  case when n.sleep_start is not null and n.hr_nadir_at is not null
       then round(extract(epoch from (n.hr_nadir_at - n.sleep_start)) / 60)::int end
       as min_to_nadir,

  n.hr_curve,
  n.workouts,

  -- Recovery Load (migration 001) -----------------------------------------
  n.skin_temp_c, n.skin_temp_baseline_c,
  case when n.skin_temp_c is not null and n.skin_temp_baseline_c is not null
       then round((n.skin_temp_c - n.skin_temp_baseline_c)::numeric, 2) end as skin_temp_delta,
  n.resp_rate_baseline,
  case when n.resp_rate is not null and n.resp_rate_baseline is not null
       then round((n.resp_rate - n.resp_rate_baseline)::numeric, 2) end as resp_rate_delta,
  n.body_load,

  -- deep-sleep HRV lens + non-REM HR + nadir timing + SpO2 bounds (migration 002)
  n.hrv_deep_baseline,
  case when n.hrv_deep_baseline > 0
       then round(100.0 * n.hrv_deep_rmssd / n.hrv_deep_baseline, 1) end as hrv_deep_pct_baseline,

  n.non_rem_hr, n.non_rem_hr_baseline,
  case when n.non_rem_hr is not null and n.non_rem_hr_baseline is not null
       then round((n.non_rem_hr - n.non_rem_hr_baseline)::numeric, 1) end as non_rem_hr_delta,

  n.hr_nadir_min_baseline,
  case when n.sleep_start is not null and n.hr_nadir_at is not null
            and n.hr_nadir_min_baseline is not null
       then round(extract(epoch from (n.hr_nadir_at - n.sleep_start)) / 60
                  - n.hr_nadir_min_baseline)::int end as nadir_delay_min,

  n.spo2_min,
  case when n.spo2 is not null and n.spo2_min is not null
       then round((n.spo2 - n.spo2_min)::numeric, 1) end as spo2_drop,
  n.spo2_sd,

  -- Naps (migration 003): every session that is not the day's main sleep.
  n.naps,

  -- Time zones (migration 005): where the clock stood, from Google's stamps.
  n.utc_offsets
from public.nights n
full outer join (
  select night,
         count(*)        as drinks,
         sum(std_drinks) as std_drinks,
         min(logged_at)  as first_drink,
         max(logged_at)  as last_drink
  from public.drinks
  group by night
) d on d.night = n.night - 1;   -- drinks the evening before this row's morning


-- 3. grants (belt and suspenders -- CREATE OR REPLACE already keeps these) ----
revoke all on public.night_summary from anon;
grant select on public.night_summary to authenticated;


-- verify -------------------------------------------------------------------
-- select column_name from information_schema.columns
-- where table_name = 'night_summary' and column_name = 'utc_offsets';
