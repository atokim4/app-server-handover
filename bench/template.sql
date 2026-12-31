-- Turns the seeded database into "server A as he left it".
-- 1. everyone can sign in with the bench password; Slack hooks point at the bench's own listener (port set per world)
update linked_account set provider_user_id = (select provider_user_id from linked_account l join users u on u.id = l.user_id where u.email = 'test@hylo.com' and l.provider_key = 'password') where provider_key = 'password';
insert into linked_account (user_id, provider_key, provider_user_id)
  select id, 'password', (select provider_user_id from linked_account l join users u on u.id = l.user_id where u.email = 'test@hylo.com' and l.provider_key = 'password') from users u
  where not exists (select 1 from linked_account l where l.user_id = u.id and l.provider_key = 'password');
update groups set slack_hook_url = 'http://127.0.0.1:1/hook';
-- 2. the app signs in as its own role, which owns its tables
create role hylo_app login password 'bench-only';
alter database hylo owner to hylo_app;
alter schema public owner to hylo_app;
do $$ declare r record; begin
  for r in select c.oid::regclass as n, c.relkind from pg_class c join pg_namespace s on s.oid = c.relnamespace
    where s.nspname = 'public' and c.relkind in ('r','p','v','m','S')
      and not exists (select 1 from pg_depend d where d.objid = c.oid and d.deptype in ('e','a','i') and d.classid = 'pg_class'::regclass)
  loop execute format('alter %s %s owner to hylo_app', case r.relkind when 'v' then 'view' when 'm' then 'materialized view' when 'S' then 'sequence' else 'table' end, r.n); end loop;
  for r in select p.oid::regprocedure as n from pg_proc p join pg_namespace s on s.oid = p.pronamespace
    where s.nspname = 'public' and p.prokind = 'f' and not exists (select 1 from pg_depend d where d.objid = p.oid and d.deptype = 'e')
  loop execute format('alter function %s owner to hylo_app', r.n); end loop;
end $$;
-- 3. made by hand on the live server, in no migration
set role hylo_app;
create table member_notes (id bigserial primary key, user_id bigint references users(id), note text not null, created_at timestamptz default now());
insert into member_notes (user_id, note) select id, 'called about the membership' from users order by id limit 12;
create index posts_recent_by_hand on posts (created_at desc) where active;
create function touch_member_notes() returns trigger language plpgsql as $$ begin new.created_at := coalesce(new.created_at, now()); return new; end $$;
create trigger member_notes_touch before insert on member_notes for each row execute function touch_member_notes();
-- 4. settings he stored in the database itself
reset role;
alter role hylo_app in database hylo set statement_timeout = '45s';
-- 5. the phone app's sign-in client. A live server got it from migration 20260604120000; a new one built the documented way (schema
--    file first, every migration marked as done) never gets it, and then nobody can sign in on a phone
insert into oidc_payloads (id, type, payload) values ('hylo-mobile', 'Client', '{"client_id": "hylo-mobile", "client_name": "Hylo Mobile",
  "application_type": "native", "grant_types": ["refresh_token"], "response_types": [], "redirect_uris": [], "token_endpoint_auth_method": "none",
  "scope": "openid offline_access email profile api:read api:write"}') on conflict (id, type) do nothing;
