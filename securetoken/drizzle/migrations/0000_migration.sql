create extension if not exists pgcrypto with schema extensions;

create type public.org_role as enum ('owner','admin','member');

create table public.organizations (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  rpm_limit int not null default 60,
  daily_token_budget bigint not null default 500000,
  user_daily_token_budget bigint not null default 200000,
  user_rpm_limit int not null default 30,
  created_at timestamptz not null default now()
);
create table public.org_members (
  org_id uuid not null references public.organizations(id) on delete cascade,
  user_id uuid not null,
  role public.org_role not null default 'member',
  created_at timestamptz not null default now(),
  primary key (org_id, user_id)
);
create table public.api_keys (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.organizations(id) on delete cascade,
  user_id uuid not null,
  name text not null,
  prefix text not null,
  key_hash text not null unique,
  rpm_limit int,
  created_at timestamptz not null default now(),
  last_used_at timestamptz,
  revoked_at timestamptz
);
create table public.model_servers (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.organizations(id) on delete cascade,
  name text not null,
  kind text not null default 'openai_compat',
  base_url text not null,
  api_key_secret_name text,
  priority int not null default 100,
  enabled boolean not null default true,
  created_at timestamptz not null default now()
);
create table public.models (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.organizations(id) on delete cascade,
  server_id uuid not null references public.model_servers(id) on delete cascade,
  alias text not null,
  upstream_model text not null,
  tags text[] not null default '{}',
  context_window int not null default 8192,
  enabled boolean not null default true,
  created_at timestamptz not null default now()
);
create index on public.models(org_id, alias);
create table public.requests (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.organizations(id) on delete cascade,
  user_id uuid not null,
  api_key_id uuid references public.api_keys(id) on delete set null,
  session_id text not null,
  endpoint text not null,
  requested_model text,
  model_alias text,
  upstream_model text,
  server_id uuid references public.model_servers(id) on delete set null,
  stream boolean not null default false,
  status text not null default 'pending',
  http_status int,
  input_tokens int not null default 0,
  output_tokens int not null default 0,
  total_tokens int not null default 0,
  usage_estimated boolean not null default false,
  latency_ms int,
  error text,
  created_at timestamptz not null default now(),
  completed_at timestamptz
);
create index on public.requests(org_id, created_at desc);
create table public.wallets (
  org_id uuid not null references public.organizations(id) on delete cascade,
  user_id uuid not null,
  balance bigint not null default 1000000,
  updated_at timestamptz not null default now(),
  primary key (org_id, user_id)
);
create table public.daily_usage (
  org_id uuid not null references public.organizations(id) on delete cascade,
  user_id uuid not null,
  day date not null,
  tokens bigint not null default 0,
  requests int not null default 0,
  primary key (org_id, user_id, day)
);
create table public.rate_counters (
  scope text not null,
  window_start timestamptz not null,
  count int not null default 0,
  primary key (scope, window_start)
);
create table public.audit_log (
  id bigserial primary key,
  org_id uuid references public.organizations(id) on delete set null,
  actor_user_id uuid,
  api_key_id uuid,
  request_id uuid,
  event_type text not null,
  detail jsonb not null default '{}',
  prev_hash text,
  hash text,
  created_at timestamptz not null default now()
);
create index on public.audit_log(org_id, id desc);

-- grants
grant select on public.organizations, public.org_members, public.requests, public.wallets, public.daily_usage, public.audit_log to authenticated;
grant update on public.organizations to authenticated;
grant select, update on public.api_keys to authenticated;
grant select, insert, update, delete on public.model_servers, public.models to authenticated;
grant all on public.organizations, public.org_members, public.api_keys, public.model_servers, public.models, public.requests, public.wallets, public.daily_usage, public.rate_counters to service_role;
grant select, insert on public.audit_log to service_role;
grant usage on sequence public.audit_log_id_seq to service_role;

alter table public.organizations enable row level security;
alter table public.org_members enable row level security;
alter table public.api_keys enable row level security;
alter table public.model_servers enable row level security;
alter table public.models enable row level security;
alter table public.requests enable row level security;
alter table public.wallets enable row level security;
alter table public.daily_usage enable row level security;
alter table public.rate_counters enable row level security;
alter table public.audit_log enable row level security;

create or replace function public.is_org_member(_org uuid, _uid uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists(select 1 from org_members where org_id=_org and user_id=_uid) $$;
create or replace function public.is_org_admin(_org uuid, _uid uuid) returns boolean
language sql stable security definer set search_path = public as $$
  select exists(select 1 from org_members where org_id=_org and user_id=_uid and role in ('owner','admin')) $$;

create policy "members read org" on public.organizations for select to authenticated using (public.is_org_member(id, auth.uid()));
create policy "admins update org" on public.organizations for update to authenticated using (public.is_org_admin(id, auth.uid()));
create policy "members read members" on public.org_members for select to authenticated using (public.is_org_member(org_id, auth.uid()));
create policy "own keys or admin" on public.api_keys for select to authenticated using (user_id = auth.uid() or public.is_org_admin(org_id, auth.uid()));
create policy "revoke own keys" on public.api_keys for update to authenticated using (user_id = auth.uid() or public.is_org_admin(org_id, auth.uid()));
create policy "members read servers" on public.model_servers for select to authenticated using (public.is_org_member(org_id, auth.uid()));
create policy "admins write servers" on public.model_servers for all to authenticated using (public.is_org_admin(org_id, auth.uid())) with check (public.is_org_admin(org_id, auth.uid()));
create policy "members read models" on public.models for select to authenticated using (public.is_org_member(org_id, auth.uid()));
create policy "admins write models" on public.models for all to authenticated using (public.is_org_admin(org_id, auth.uid())) with check (public.is_org_admin(org_id, auth.uid()));
create policy "own or admin requests" on public.requests for select to authenticated using (user_id = auth.uid() or public.is_org_admin(org_id, auth.uid()));
create policy "own or admin wallets" on public.wallets for select to authenticated using (user_id = auth.uid() or public.is_org_admin(org_id, auth.uid()));
create policy "own or admin usage" on public.daily_usage for select to authenticated using (user_id = auth.uid() or public.is_org_admin(org_id, auth.uid()));
create policy "admins read audit" on public.audit_log for select to authenticated using (public.is_org_admin(org_id, auth.uid()) or actor_user_id = auth.uid());

-- audit: hash chain + immutability
create or replace function public.audit_chain() returns trigger language plpgsql security definer set search_path = public, extensions as $$
declare last text;
begin
  perform pg_advisory_xact_lock(424242);
  select hash into last from audit_log order by id desc limit 1;
  new.prev_hash := coalesce(last, 'GENESIS');
  new.created_at := now();
  new.hash := encode(extensions.digest(new.prev_hash || '|' || new.id::text || '|' || coalesce(new.org_id::text,'') || '|' || new.event_type || '|' || new.detail::text || '|' || to_char(new.created_at at time zone 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'), 'sha256'), 'hex');
  return new;
end $$;
create trigger audit_chain before insert on public.audit_log for each row execute function public.audit_chain();
create or replace function public.audit_immutable() returns trigger language plpgsql as $$
begin raise exception 'audit_log is append-only'; end $$;
create trigger audit_no_update before update or delete on public.audit_log for each row execute function public.audit_immutable();
create trigger audit_no_truncate before truncate on public.audit_log for each statement execute function public.audit_immutable();

create or replace function public.verify_audit_chain() returns table(checked bigint, first_broken_id bigint)
language plpgsql stable security definer set search_path = public, extensions as $$
declare r record; prev text := 'GENESIS'; n bigint := 0; broken bigint := null; h text;
begin
  for r in select * from audit_log order by id loop
    n := n + 1;
    h := encode(extensions.digest(prev || '|' || r.id::text || '|' || coalesce(r.org_id::text,'') || '|' || r.event_type || '|' || r.detail::text || '|' || to_char(r.created_at at time zone 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'), 'sha256'), 'hex');
    if r.prev_hash <> prev or r.hash <> h then broken := r.id; exit; end if;
    prev := r.hash;
  end loop;
  return query select n, broken;
end $$;
grant execute on function public.verify_audit_chain() to authenticated;

-- rate limit: atomic per-minute counter
create or replace function public.hit_rate(_scope text, _limit int) returns int
language plpgsql security definer set search_path = public as $$
declare w timestamptz := date_trunc('minute', now()); c int;
begin
  insert into rate_counters(scope, window_start, count) values (_scope, w, 1)
  on conflict (scope, window_start) do update set count = rate_counters.count + 1
  returning count into c;
  if c > _limit then return 60 - extract(second from now())::int; end if;
  return 0;
end $$;
revoke execute on function public.hit_rate(text,int) from public, anon, authenticated;
grant execute on function public.hit_rate(text,int) to service_role;

-- finalize usage: tokens, wallet debit, daily usage
create or replace function public.finalize_request(_id uuid, _status text, _http int, _in int, _out int, _est boolean, _latency int, _error text)
returns void language plpgsql security definer set search_path = public as $$
declare r requests%rowtype; tot int := coalesce(_in,0)+coalesce(_out,0);
begin
  update requests set status=_status, http_status=_http, input_tokens=coalesce(_in,0), output_tokens=coalesce(_out,0),
    total_tokens=tot, usage_estimated=_est, latency_ms=_latency, error=_error, completed_at=now()
  where id=_id returning * into r;
  if not found then return; end if;
  insert into daily_usage(org_id,user_id,day,tokens,requests) values (r.org_id,r.user_id,(now() at time zone 'utc')::date,tot,1)
  on conflict (org_id,user_id,day) do update set tokens=daily_usage.tokens+tot, requests=daily_usage.requests+1;
  update wallets set balance = balance - tot, updated_at=now() where org_id=r.org_id and user_id=r.user_id;
end $$;
revoke execute on function public.finalize_request(uuid,text,int,int,int,boolean,int,text) from public, anon, authenticated;
grant execute on function public.finalize_request(uuid,text,int,int,int,boolean,int,text) to service_role;

-- new user bootstrap
create or replace function public.handle_new_user() returns trigger language plpgsql security definer set search_path = public as $$
declare o uuid; s uuid;
begin
  insert into organizations(name) values (coalesce(split_part(new.email,'@',1),'My') || '''s workspace') returning id into o;
  insert into org_members(org_id,user_id,role) values (o,new.id,'owner');
  insert into wallets(org_id,user_id) values (o,new.id);
  insert into model_servers(org_id,name,kind,base_url,priority) values (o,'Built-in test model','builtin_echo','builtin://echo',1000) returning id into s;
  insert into models(org_id,server_id,alias,upstream_model,tags,context_window) values (o,s,'st-echo','echo',array['test'],8192);
  insert into audit_log(org_id,actor_user_id,event_type,detail) values (o,new.id,'admin.org_created',jsonb_build_object('email',new.email));
  return new;
end $$;
create trigger on_auth_user_created after insert on auth.users for each row execute function public.handle_new_user();

alter publication supabase_realtime add table public.requests;