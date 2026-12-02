create table if not exists public.stock_monitor_reviews (
    id uuid primary key default gen_random_uuid(),
    owner_id uuid not null references auth.users(id) on delete cascade,
    created_at timestamptz not null default now(),
    review jsonb not null check (jsonb_typeof(review) = 'object' and octet_length(review::text) <= 8192)
);

alter table public.stock_monitor_reviews enable row level security;
revoke all on public.stock_monitor_reviews from public, anon, authenticated;
grant select, insert on public.stock_monitor_reviews to authenticated;
create policy stock_monitor_reviews_own_read on public.stock_monitor_reviews
    for select to authenticated using (owner_id = (select auth.uid()));
create policy stock_monitor_reviews_own_insert on public.stock_monitor_reviews
    for insert to authenticated with check (owner_id = (select auth.uid()));
