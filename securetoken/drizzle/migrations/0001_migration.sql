drop trigger if exists on_auth_user_created on auth.users;
drop function if exists public.handle_new_user();

create or replace function public.ensure_workspace() returns uuid
language plpgsql security definer set search_path = public as $$
declare o uuid; s uuid; uid uuid := auth.uid(); em text := auth.jwt()->>'email';
begin
  if uid is null then raise exception 'not authenticated'; end if;
  select org_id into o from org_members where user_id=uid order by created_at limit 1;
  if o is not null then return o; end if;
  insert into organizations(name) values (coalesce(nullif(split_part(em,'@',1),''),'My') || '''s workspace') returning id into o;
  insert into org_members(org_id,user_id,role) values (o,uid,'owner');
  insert into wallets(org_id,user_id) values (o,uid);
  insert into model_servers(org_id,name,kind,base_url,priority) values (o,'Built-in test model','builtin_echo','builtin://echo',1000) returning id into s;
  insert into models(org_id,server_id,alias,upstream_model,tags,context_window) values (o,s,'st-echo','echo',array['test'],8192);
  insert into audit_log(org_id,actor_user_id,event_type,detail) values (o,uid,'admin.org_created',jsonb_build_object('email',em));
  return o;
end $$;
revoke execute on function public.ensure_workspace() from public, anon;
grant execute on function public.ensure_workspace() to authenticated;