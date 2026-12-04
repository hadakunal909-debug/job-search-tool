-- MIGRATION_auth.sql -- open sign-up: an email and a Google identity on every account, and
-- somewhere for a one-time code to live while it is being typed in.
--
-- Until this, the only way an account came into existence was an admin typing a username into
-- /admin/users. Anyone can now create one -- with Google, or with an email address proved by a
-- six-digit code -- and both need the account to remember WHICH email and WHICH Google identity
-- it belongs to.
--
-- THE INVARIANT: an email stored on `users` HAS BEEN PROVED. Nothing writes users.email except
-- (a) a code-verified sign-up, (b) a code-verified "add an email" on /profile, and (c) Google
-- with email_verified=true. That is why there is no `email_verified_at` column: an unproved
-- email never reaches this table, so it would be true on every row. Unproved addresses live in
-- auth_codes, below, and nowhere else.
--
-- Usernames stay the primary key. Six tables cascade from users(username), and the app, the
-- extension token and the analytics stream all key on it, so a new account is given a username
-- derived from its email (authflow.derive_username) rather than the key changing shape.
--
-- RUN ORDER: this is ADDITIVE and safe before the deploy. The old code never selects either new
-- column, and the new code's select ladder (db._USER_COLS) falls back to the old column list
-- when they are absent -- so the deploy and this migration can land in either order.

alter table public.users add column if not exists email text;
alter table public.users add column if not exists google_sub text;

-- One account per address and per Google identity. Partial, so the existing accounts -- which
-- have neither -- do not collide with each other on NULL. Emails are always stored lowercased
-- (authflow.norm_email), so a plain index on the column is the case-insensitive one.
create unique index if not exists users_email_key
  on public.users (email) where email is not null;
create unique index if not exists users_google_sub_key
  on public.users (google_sub) where google_sub is not null;

-- A code in flight. One row per (email, purpose): asking again REPLACES the row, so an old code
-- stops working the moment a new one is sent.
--
--   purpose   'signup' -- payload is the pbkdf2 hash of the password chosen at sign-up; the
--                         users row is only created once the code is proved, so an abandoned
--                         sign-up never becomes an account.
--             'reset'  -- forgot-password; payload is empty.
--             'link'   -- add an email to an existing account; payload is the username.
--   code_hash HMAC-SHA256(APP_SECRET, purpose|email|code). Never the code itself: a database
--             read must not be a way to sign in as somebody.
--   attempts  wrong guesses against THIS code. Capped (authflow.CODE_MAX_ATTEMPTS); past it the
--             row is dead and a new code has to be requested.
--   sends     codes sent in the current window, so the resend button cannot be used to flood
--             somebody's inbox.
create table if not exists public.auth_codes (
  email       text        not null,
  purpose     text        not null,
  code_hash   text        not null,
  payload     text        not null default '',
  expires_at  timestamptz not null,
  attempts    integer     not null default 0,
  sends       integer     not null default 1,
  sent_at     timestamptz not null default now(),
  created_at  timestamptz not null default now(),
  primary key (email, purpose)
);

-- db.py marks this LAST -- without it PostgREST answers from its cached schema and every
-- column above reads as missing until it happens to reload.
notify pgrst, 'reload schema';
