-- Project 1: durable approval-queue automation around the existing support agent.
create table if not exists inbound_messages (
  id uuid primary key default gen_random_uuid(),
  source text not null,
  external_id text not null,
  customer_ref text not null,
  body text not null,
  received_at timestamptz not null default now(),
  unique (source, external_id)
);

create table if not exists processing_runs (
  id uuid primary key default gen_random_uuid(),
  message_id uuid not null unique references inbound_messages(id),
  status text not null default 'QUEUED'
    check (status in ('QUEUED','PROCESSING','REVIEW_REQUIRED','AUTO_APPROVED','BLOCKED','FAILED')),
  attempts int not null default 0,
  last_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists proposals (
  id uuid primary key default gen_random_uuid(),
  run_id uuid not null references processing_runs(id),
  version int not null,
  reply_text text not null,
  intent text not null,
  evidence jsonb not null default '[]'::jsonb,
  created_by text not null,
  created_at timestamptz not null default now(),
  unique (run_id, version)
);

create table if not exists gate_results (
  id bigserial primary key,
  run_id uuid not null references processing_runs(id),
  proposal_version int not null,
  gate text not null,
  outcome text not null check (outcome in ('PASS','REVIEW_REQUIRED','HARD_BLOCK')),
  detail text,
  unique (run_id, proposal_version, gate)
);

create table if not exists review_cases (
  id uuid primary key default gen_random_uuid(),
  run_id uuid not null unique references processing_runs(id),
  status text not null check (status in ('PENDING','APPROVED','REJECTED','BLOCKED')),
  current_proposal_version int not null,
  block_reason text,
  created_at timestamptz not null default now(),
  decided_by text,
  decided_at timestamptz
);

create table if not exists review_decisions (
  id uuid primary key default gen_random_uuid(),
  case_id uuid not null references review_cases(id),
  reviewer text not null,
  action text not null check (action in ('APPROVE','EDIT','REJECT')),
  proposal_version int not null,
  edited_reply text,
  created_at timestamptz not null default now()
);

create table if not exists dispatches (
  id uuid primary key default gen_random_uuid(),
  case_id uuid not null references review_cases(id),
  proposal_version int not null,
  idempotency_key text not null unique,
  status text not null default 'PENDING' check (status in ('PENDING','SENDING','SENT','FAILED')),
  attempts int not null default 0,
  sink_ref text,
  created_at timestamptz not null default now(),
  sent_at timestamptz
);

create table if not exists sink_messages (
  idempotency_key text primary key,
  case_id uuid not null,
  payload jsonb not null,
  created_at timestamptz not null default now()
);

create table if not exists jobs (
  id bigserial primary key,
  kind text not null,
  payload jsonb not null,
  status text not null default 'QUEUED' check (status in ('QUEUED','RUNNING','DONE','FAILED')),
  run_after timestamptz not null default now(),
  attempts int not null default 0,
  last_error text,
  locked_at timestamptz
);

create table if not exists audit_events (
  id bigserial primary key,
  aggregate_type text not null,
  aggregate_id uuid not null,
  seq int not null,
  event_type text not null,
  actor_type text not null,
  actor_id text not null,
  payload jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  unique (aggregate_type, aggregate_id, seq)
);

create or replace function audit_events_append_only() returns trigger as $$
begin
  raise exception 'audit_events is append-only';
end;
$$ language plpgsql;

drop trigger if exists audit_events_no_update on audit_events;
create trigger audit_events_no_update before update or delete on audit_events
  for each row execute function audit_events_append_only();

create index if not exists jobs_claim_idx on jobs (status, run_after, id);
create index if not exists dispatches_claim_idx on dispatches (status, id);

create table if not exists eval_runs (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  runs_scored int not null,
  metrics jsonb not null
);
