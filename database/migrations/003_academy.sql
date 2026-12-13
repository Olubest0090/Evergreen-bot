-- Evergreen Academy migration.
-- Adds only academy_* tables. Does not touch existing alliance or econ_ tables.
create table if not exists public.academy_subjects (
    id bigserial primary key,
    guild_id bigint not null,
    name text not null,
    description text not null default '',
    active boolean not null default true,
    created_at timestamptz not null default now(),
    unique (guild_id, name)
);

create table if not exists public.academy_questions (
    id bigserial primary key,
    guild_id bigint not null,
    subject_id bigint not null references public.academy_subjects(id) on delete cascade,
    prompt text not null,
    options jsonb not null default '[]'::jsonb,
    correct_option integer,
    explanation text not null default '',
    points integer not null default 1 check (points > 0),
    active boolean not null default true,
    created_at timestamptz not null default now(),
    check (correct_option is null or correct_option >= 0)
);

create table if not exists public.academy_submissions (
    id bigserial primary key,
    guild_id bigint not null,
    user_id bigint not null,
    subject_id bigint not null references public.academy_subjects(id),
    answers jsonb not null default '[]'::jsonb,
    auto_score integer not null default 0,
    max_score integer not null default 0,
    status text not null default 'pending' check (status in ('pending','graded')),
    graded_by bigint,
    final_score integer,
    feedback text,
    submitted_at timestamptz not null default now(),
    graded_at timestamptz
);

create index if not exists academy_subjects_guild_idx on public.academy_subjects(guild_id, active);
create index if not exists academy_questions_subject_idx on public.academy_questions(guild_id, subject_id, active);
create index if not exists academy_submissions_pending_idx on public.academy_submissions(guild_id, status, submitted_at);

alter table public.academy_subjects enable row level security;
alter table public.academy_questions enable row level security;
alter table public.academy_submissions enable row level security;
