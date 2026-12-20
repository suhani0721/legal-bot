-- =====================================================================
--  Nyaya Sahayak - database setup
--  HOW TO USE: Supabase dashboard -> SQL Editor -> New query ->
--  paste this whole file -> click "Run". Running it twice is safe.
-- =====================================================================

-- 1. Turn on vector search (pgvector)
create extension if not exists vector;

-- 2. The law library: one row per section (or part of a long section)
create table if not exists law_chunks (
  id          bigserial primary key,
  book        text not null,               -- PDF file name, e.g. BNS.pdf
  book_title  text not null,               -- e.g. Bharatiya Nyaya Sanhita, 2023
  act         text not null,               -- short code, e.g. BNS
  unit        text not null default 'Section',  -- Section / Article / Page / Schedule
  section     text,                        -- e.g. 103, 498A, 21
  heading     text,                        -- e.g. Punishment for murder
  page        int,                         -- page number in the PDF (starts at 1)
  content     text not null,               -- the text itself
  embedding   vector(768),                 -- meaning of the text as 768 numbers
  fts         tsvector generated always as (
                to_tsvector('english',
                  coalesce(act, '') || ' ' || coalesce(section, '') || ' ' ||
                  coalesce(heading, '') || ' ' || content)
              ) stored
);
create index if not exists law_chunks_fts_idx      on law_chunks using gin (fts);
create index if not exists law_chunks_embedding_idx on law_chunks using hnsw (embedding vector_cosine_ops);
create index if not exists law_chunks_section_idx  on law_chunks (act, section);
create index if not exists law_chunks_book_idx     on law_chunks (book);

-- 3. Bot users
create table if not exists bot_users (
  tg_id       bigint primary key,            -- Telegram user id
  name        text,
  language    text not null default 'auto',  -- 'auto' or a code like 'hi', 'ta'
  is_allowed  boolean not null default false,-- true after entering the access code
  created_at  timestamptz not null default now(),
  last_seen   timestamptz not null default now()
);

-- 4. Questions per user per day (for the daily limit). Days are counted in India time.
create table if not exists usage_daily (
  tg_id      bigint not null,
  day        date not null default (now() at time zone 'Asia/Kolkata')::date,
  questions  int not null default 0,
  primary key (tg_id, day)
);

-- 5. Thumbs up / down
create table if not exists feedback (
  id          bigserial primary key,
  tg_id       bigint,
  rating      smallint,          -- 1 = thumbs up, -1 = thumbs down
  question    text,
  answer      text,
  created_at  timestamptz not null default now()
);

-- 6. Lock the tables: only the bot (using the secret/service key) can read or write them.
alter table law_chunks  enable row level security;
alter table bot_users   enable row level security;
alter table usage_daily enable row level security;
alter table feedback    enable row level security;

-- 7. Search function: mixes "search by meaning" and "search by words"
--    (Reciprocal Rank Fusion), returns the best matches first.
create or replace function hybrid_search(
  query_text       text,
  query_embedding  vector(768),
  match_count      int   default 8,
  full_text_weight float default 1.0,
  semantic_weight  float default 1.0,
  rrf_k            int   default 50
)
returns table (
  id bigint, book text, book_title text, act text, unit text,
  section text, heading text, page int, content text, score float
)
language sql stable
as $$
with full_text as (
  select c.id,
         row_number() over (order by ts_rank_cd(c.fts, websearch_to_tsquery('english', query_text)) desc) as rank_ix
  from law_chunks c
  where coalesce(query_text, '') <> ''
    and c.fts @@ websearch_to_tsquery('english', query_text)
  order by rank_ix
  limit least(match_count, 30) * 2
),
semantic as (
  select c.id,
         row_number() over (order by c.embedding <=> query_embedding) as rank_ix
  from law_chunks c
  where c.embedding is not null
  order by rank_ix
  limit least(match_count, 30) * 2
)
select c.id, c.book, c.book_title, c.act, c.unit, c.section, c.heading, c.page, c.content,
       (coalesce(1.0 / (rrf_k + ft.rank_ix), 0.0) * full_text_weight +
        coalesce(1.0 / (rrf_k + s.rank_ix), 0.0) * semantic_weight)::float as score
from full_text ft
full outer join semantic s on ft.id = s.id
join law_chunks c on c.id = coalesce(ft.id, s.id)
order by score desc
limit least(match_count, 30);
$$;

-- 8. Add one question to today's count and return the new total
create or replace function bump_usage(p_tg_id bigint)
returns int
language plpgsql
as $$
declare
  v_count int;
begin
  insert into usage_daily (tg_id, day, questions)
  values (p_tg_id, (now() at time zone 'Asia/Kolkata')::date, 1)
  on conflict (tg_id, day) do update set questions = usage_daily.questions + 1
  returning questions into v_count;
  return v_count;
end;
$$;

-- 9. Total questions asked today (for the /stats command)
create or replace function usage_today()
returns int
language sql stable
as $$
  select coalesce(sum(questions), 0)::int
  from usage_daily
  where day = (now() at time zone 'Asia/Kolkata')::date;
$$;

-- 10. Only the bot's secret key may call these functions
revoke execute on function hybrid_search(text, vector, int, float, float, int) from public, anon, authenticated;
revoke execute on function bump_usage(bigint) from public, anon, authenticated;
revoke execute on function usage_today() from public, anon, authenticated;
grant  execute on function hybrid_search(text, vector, int, float, float, int) to service_role;
grant  execute on function bump_usage(bigint) to service_role;
grant  execute on function usage_today() to service_role;

-- 11. Recent web search results (also in supabase_web_search.sql, for projects set up earlier)
create table if not exists web_cache (
  key         text primary key,                  -- fingerprint of the question
  query       text,                              -- the question that was searched
  pages       jsonb not null,                    -- pages found: title, link, site, text
  created_at  timestamptz not null default now()
);
alter table web_cache enable row level security;
