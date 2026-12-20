-- =====================================================================
--  Nyaya Sahayak - update for WEB SEARCH (run once)
--  HOW TO USE: Supabase dashboard -> SQL Editor -> New query ->
--  paste this whole file -> click "Run". Running it twice is safe.
-- =====================================================================

-- Recent web search results, so the same question is not searched again for a few days
-- (faster answers, and it saves the free search limits).
create table if not exists web_cache (
  key         text primary key,                  -- fingerprint of the question
  query       text,                              -- the question that was searched
  pages       jsonb not null,                    -- pages found: title, link, site, text
  created_at  timestamptz not null default now()
);

-- Lock it like the other tables: only the bot (secret/service key) can read or write it.
alter table web_cache enable row level security;
