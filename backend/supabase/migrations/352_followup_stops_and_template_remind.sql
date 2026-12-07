-- Migration 352 — v9.2 wave 2 (P29, P33). Approved by Keerthi on 2026-11-28. Applied live as "351_followup_stops_and_template_remind" (renumbered: 351 was taken by 351_companion_app_data_log.sql).
-- Follow-ups started from the new "Start a follow-up" sheet can stop for Booked / Lost customers.
-- Off by default, so every existing follow-up step keeps behaving exactly as before.
alter table public.reengagement_steps
  add column if not exists stop_on_booked boolean not null default false,
  add column if not exists stop_on_lost boolean not null default false;

-- A carousel (or any template) can ask for one bell when Meta approves it. Nothing is sent by itself.
alter table public.message_templates
  add column if not exists remind_on_approval boolean not null default false;
