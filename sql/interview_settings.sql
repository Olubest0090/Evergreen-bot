-- Run once in Supabase -> SQL Editor.
-- Stores the custom interview questions set with /interview questions set.
create table if not exists public.interview_settings (
  guild_id   bigint primary key,
  questions  text,
  updated_by bigint,
  updated_at timestamptz default now()
);
