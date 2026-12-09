-- AstroTamil 9 Dec point 1: each starter chip says who it fits, so a married person never sees "when will I marry?".
-- chip_pair shows a seed only when packs.chip_audience.fits(text, audience, the person's chat facts) is true;
-- 'all' rows fall back to code's reading of the words. Additive with a default: code without it keeps working.
alter table public.companion_chips
  add column if not exists audience text not null default 'all'
    check (audience in ('all', 'unmarried', 'married', 'has_children', 'working', 'business'));
