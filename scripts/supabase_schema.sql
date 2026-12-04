-- APEX hybrid: Supabase schema. لم يُنفَّذ على Supabase حقيقي (لا حساب متاح). غير مختبر حيًا.
create table if not exists audit_events (
  id bigserial primary key, ts bigint not null, actor text not null, action text not null,
  detail jsonb, prev_hash text not null, hash text not null);
create or replace function audit_block() returns trigger language plpgsql as $$
begin raise exception 'audit_events is append-only'; end $$;
drop trigger if exists audit_no_update on audit_events;
create trigger audit_no_update before update or delete on audit_events for each row execute function audit_block();
drop trigger if exists audit_no_truncate on audit_events;
create trigger audit_no_truncate before truncate on audit_events for each statement execute function audit_block();
create table if not exists task_state (task_id text primary key, status text, payload jsonb, updated_at bigint);
create table if not exists learned_skills (name text primary key, code text, tests text, created_at bigint);
create table if not exists episodic_lessons (id bigserial primary key, lesson text, context text, created_at bigint);
alter table audit_events enable row level security;
alter table task_state enable row level security;
alter table learned_skills enable row level security;
alter table episodic_lessons enable row level security;
