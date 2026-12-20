
create schema if not exists fg_private;
revoke all on schema fg_private from public, anon, authenticated;
grant usage on schema fg_private to service_role;

create table fg_private.accounts (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now()
);
create table fg_private.access_keys (
  id uuid primary key default gen_random_uuid(),
  account_id uuid not null references fg_private.accounts(id) on delete cascade,
  key_hash text not null unique check (key_hash ~ '^[a-f0-9]{64}$'),
  hint text not null,
  created_at timestamptz not null default now(),
  revoked_at timestamptz
);
create index access_keys_account_idx on fg_private.access_keys(account_id);
create table fg_private.sessions (
  token_hash text primary key check (token_hash ~ '^[a-f0-9]{64}$'),
  key_id uuid not null references fg_private.access_keys(id) on delete cascade,
  created_at timestamptz not null default now(),
  last_seen timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '7 days',
  revoked_at timestamptz
);
create index sessions_key_idx on fg_private.sessions(key_id);
create index sessions_expiry_idx on fg_private.sessions(expires_at);
create table fg_private.rate_limits (
  bucket text primary key,
  hits integer not null default 1,
  expires_at timestamptz not null
);
alter table fg_private.accounts enable row level security;
alter table fg_private.access_keys enable row level security;
alter table fg_private.sessions enable row level security;
alter table fg_private.rate_limits enable row level security;
grant select, insert, update, delete on all tables in schema fg_private to service_role;
revoke all on all tables in schema fg_private from public, anon, authenticated;

create or replace function public.fg_identity(action text, payload jsonb)
returns jsonb language plpgsql security invoker set search_path = '' as $$
declare
  aid uuid; kid uuid; kh text; sh text; rh text; n integer; expires timestamptz;
  hint text;
begin
  
  if action in ('register','login') then
    rh := payload->>'rate_hash';
    if rh is null or rh !~ '^[a-f0-9]{64}$' then return jsonb_build_object('error','invalid_request'); end if;
    insert into fg_private.rate_limits(bucket,expires_at)
      values(action || ':' || rh || ':' || floor(extract(epoch from now())/600)::text, now()+interval '20 minutes')
      on conflict(bucket) do update set hits=fg_private.rate_limits.hits+1 returning hits into n;
    if n > (case when action='register' then 10 else 30 end) then
      return jsonb_build_object('error','rate_limited');
    end if;
    delete from fg_private.rate_limits where expires_at < now();
    delete from fg_private.sessions where expires_at < now()-interval '1 day';
    kh := payload->>'key_hash'; sh := payload->>'session_hash';
    if kh is null or kh !~ '^[a-f0-9]{64}$' or sh is null or sh !~ '^[a-f0-9]{64}$' then
      return jsonb_build_object('error','invalid_request');
    end if;
    if action='register' then
      hint := payload->>'hint';
      if hint is null or length(hint)>24 then return jsonb_build_object('error','invalid_request'); end if;
      insert into fg_private.accounts default values returning id into aid;
      insert into fg_private.access_keys(account_id,key_hash,hint) values(aid,kh,hint) returning id into kid;
    else
      select id,account_id,access_keys.hint into kid,aid,hint from fg_private.access_keys
        where key_hash=kh and revoked_at is null;
      if kid is null then return jsonb_build_object('error','invalid_key'); end if;
    end if;
    insert into fg_private.sessions(token_hash,key_id) values(sh,kid) returning expires_at into expires;
    return jsonb_build_object('account_id',aid,'key_hint',hint,'expires_at',expires);
  end if;
  sh := payload->>'session_hash';
  select k.account_id,k.id,k.hint,s.expires_at into aid,kid,hint,expires
    from fg_private.sessions s join fg_private.access_keys k on k.id=s.key_id
    where s.token_hash=sh and s.revoked_at is null and k.revoked_at is null
      and s.expires_at>now() and s.last_seen>now()-interval '24 hours';
  if aid is null then return jsonb_build_object('error','unauthorized'); end if;
  if action='session' then
    update fg_private.sessions set last_seen=now() where token_hash=sh and last_seen<now()-interval '1 minute';
    return jsonb_build_object('account_id',aid,'key_hint',hint,'expires_at',expires);
  elsif action='logout' then
    update fg_private.sessions set revoked_at=now() where token_hash=sh;
  elsif action='revoke' then
    update fg_private.access_keys set revoked_at=now() where id=kid;
    update fg_private.sessions set revoked_at=now() where key_id=kid and revoked_at is null;
  else
    return jsonb_build_object('error','invalid_request');
  end if;
  return jsonb_build_object('ok',true);
end;
$$;
revoke all on function public.fg_identity(text,jsonb) from public, anon, authenticated;
grant execute on function public.fg_identity(text,jsonb) to service_role;
