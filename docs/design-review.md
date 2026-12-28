# Design review (external, ChatGPT) - three AI automation projects

Requested by the project owner on 2026-12-28: take the three project shapes to his own ChatGPT
account and ask for the depth needed to be interview-deep rather than tutorial.

- Source: chatgpt.com, his own account, new chat "Review Automation Projects", model shown as
  "6.2 Sol High", 2026-12-28.
- The reply below is the assistant's answer as it rendered on the page, reconstructed to
  markdown from the rendered DOM (headings, lists, tables, code blocks). Text is unchanged;
  a few chart widgets in the original render appear as stray one-line headings such as
  `95%` / `77.4%`, and the answer ends where the model stopped.
- The prompt is appended at the end of this file so the review can be reproduced.

---

# **Staff Engineer Review: AI Automation Portfolio**

## **Executive verdict**

Your direction is correct, but the biggest risk is building three variations of the same architecture:

> Receive message → Call LLM → Store result → Human approval.

That is not three compelling portfolio projects. Each project needs to demonstrate a different engineering competency.

| Project | Primary competency | Differentiating feature | Current potential |
| --- | --- | --- | --- |
| 1. Support agent | Reliable and safe AI systems | Evidence-grounded generation, deterministic gates, concurrent human decisions | Very high |
| 2. Workflow engine | Integration and distributed systems | n8n, webhooks, CRM integrations, retries, crash recovery | Very high |
| 3. Inbox-to-action | Structured LLM pipelines | Measurable extraction, abstention, deterministic routing | Medium-high |

Three decisions I would make immediately:

- **Build Project 1 as your engineering flagship.** You already have substantial AI functionality. Make it operationally reliable rather than adding more AI features.
- **Actually use n8n in Project 2.** Building another Python orchestration engine does not demonstrate the tool that employers explicitly request.
- **Make Project 3 an evaluation-first project.** If it is merely an email classification and reply generator, it is a tutorial.

# **0. Shared engineering foundation**

Before discussing individual projects, establish a common set of patterns across all three.

## **Technology choices**

| Component | Choice | Why |
| --- | --- | --- |
| API | FastAPI | Typed contracts and straightforward integration |
| Database | PostgreSQL | Transactions, constraints, concurrency control |
| ORM | SQLAlchemy 2.0 | Explicit transaction management |
| Migrations | Alembic | Reproducible schema changes |
| Validation | Pydantic | Strict LLM and API output validation |
| Background jobs | PostgreSQL-backed worker | Durable without Redis or a separate broker |
| HTTP client | HTTPX | Explicit timeouts |
| Testing | pytest | Unit, integration and failure-injection tests |
| LLM | Ollama, locally hosted | No paid API credits |
| Deployment | Docker Compose | Reproducible, zero-cost local demonstration |
| CI | GitHub Actions | Automated regression tests without local LLM dependency |

**Do not use SQLite for the concurrency-critical demonstration in Projects 1 and 2.**

SQLite is acceptable for lightweight local development, but PostgreSQL gives you the concurrency primitives you are explicitly trying to demonstrate. Interviewers should be able to reproduce your concurrency tests against the database you actually recommend.

Do not introduce Kafka, Kubernetes, Celery, Redis, microservices or distributed tracing infrastructure merely to make the architecture look advanced.

## **Shared database schema**

The following tables form a logical foundation. Each project can have its own database; they do not need to share a running service.

Notation: columns are non-null unless marked nullable.

### `inbound_events`

```
id                 UUID PRIMARY KEY
source             TEXT
source_scope       TEXT
external_event_id  TEXT
event_type         TEXT
sender_id          TEXT
payload            JSONB
payload_hash       CHAR(64)
occurred_at        TIMESTAMPTZ NULL
received_at        TIMESTAMPTZ

UNIQUE (source, source_scope, external_event_id)
```

**Invariant:** One logical provider event is processed as one inbound event.

The source scope could be a WhatsApp business number, mailbox or integration account.

Do not deduplicate on message text.

| Event ID | Message | Interpretation |
| --- | --- | --- |
| M101 | Where is my order? | New event |
| M101 | Where is my order? | Duplicate delivery |
| M102 | Where is my order? | New event |
| M101 | Cancel my order | Identity conflict; quarantine |

A repeated event ID with different normalized content should not overwrite the original event.

### `webhook_receipts`

```
id               UUID PRIMARY KEY
inbound_event_id UUID NULL REFERENCES inbound_events(id)
source           TEXT
external_id      TEXT NULL
payload_hash     CHAR(64)
outcome          TEXT
received_at      TIMESTAMPTZ

INDEX (inbound_event_id, received_at)
```

Possible outcomes: `ACCEPTED`, `DUPLICATE`, `CONFLICT`, `INVALID`.

**Invariant:** Multiple delivery attempts remain observable without triggering multiple executions.

### `jobs`

```
id                UUID PRIMARY KEY
job_type          TEXT
dedup_key         TEXT UNIQUE
payload           JSONB
status            TEXT
attempt_count     INT DEFAULT 0
max_attempts      INT
available_at      TIMESTAMPTZ
lease_until       TIMESTAMPTZ NULL
lease_token       UUID NULL
last_error        TEXT NULL
created_at        TIMESTAMPTZ
updated_at        TIMESTAMPTZ

INDEX (status, available_at)
INDEX (status, lease_until)
```

**Invariant:** Each intended background operation has one durable job identity.

State machine:

Expired worker leases allow recovery. External operations with unknown outcomes require additional reconciliation if safe retries are unavailable.

A worker claims a job inside a short transaction using:

```
SELECT id
FROM jobs
WHERE status IN ('READY', 'RETRY_WAIT')
  AND available_at <= now()
ORDER BY available_at
FOR UPDATE SKIP LOCKED
LIMIT 1;
```

It then updates the status, lease expiry and lease token before committing.

The worker performs expensive operations outside the database transaction.

When it completes, it must provide its lease token. A stale worker cannot overwrite work completed by a newer worker.

### `idempotency_records`

```
scope             TEXT
idempotency_key   TEXT
request_hash      CHAR(64)
response_body     JSONB NULL
response_status   INT NULL
created_at        TIMESTAMPTZ

PRIMARY KEY (scope, idempotency_key)
```

Used for retried client commands, such as approving a review case.

**Invariant:** Repeating an identical command returns its original committed outcome. Reusing its key for a different command is rejected.

Do not confuse this with inbound webhook deduplication. They solve different problems.

### `audit_events`

```
id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY
aggregate_type    TEXT
aggregate_id      UUID
sequence_number   BIGINT
event_type        TEXT
actor_type        TEXT
actor_id          TEXT NULL
correlation_id    UUID
causation_id      BIGINT NULL
schema_version    INT
payload           JSONB
created_at        TIMESTAMPTZ

UNIQUE (aggregate_type, aggregate_id, sequence_number)
INDEX (correlation_id, id)
```

Example:

```
{
  "event_type": "REVIEW_APPROVED",
  "aggregate_type": "review_case",
  "actor_type": "human",
  "payload": {
    "previous_state": "PENDING",
    "new_state": "APPROVED",
    "proposal_version": 2
  }
}
```

Allocate aggregate sequence numbers transactionally, using a counter on the aggregate or a dedicated stream record.

**Critical rule:** Domain-state changes and their audit events commit in the same database transaction.

Make the log append-only at the application and database-permission levels. Do not claim that this makes it cryptographically tamper-proof.

# **Project 1 — Evidence-grounded support approval agent**

## **1. Architecture**

Your existing AI pipeline is already enough. The weak point is everything surrounding it.

Do not spend another week optimizing embeddings, adding agents or experimenting with classifiers before fixing persistence.

**Customer message / webhook**

**FastAPI ingestion**

Validate identity · Persist · Deduplicate · Enqueue

Existing AI pipeline — background worker

**PostgreSQL**

Messages · Cases · Decisions · Evidence · Dispatch jobs · Audit

### **Important correction to your safety model**

Do not implement this:

Run

if

any_gate_failed

send_to_human_review

Not every failure should be overridable through ordinary approval.

Classify gate outcomes into:

| Gate outcome | Action |
| --- | --- |
| `PASS` | Eligible for automatic approval under configured policy |
| `REVIEW_REQUIRED` | Human may approve or submit a corrected draft |
| `HARD_BLOCK` | Ordinary approval cannot authorize dispatch |

For example, an uncertain intent is a reasonable candidate for review. An unauthorized disclosure of another customer's information should not be bypassable using an Approve button.

For the initial release, disable real automatic sending. All dispatches go to a local test sink.

## **Exact state machines**

### **Processing run**

QUEUED
  -> PROCESSING
      -> REVIEW_REQUIRED
      -> AUTO_APPROVED
      -> BLOCKED
      -> FAILED

FAILED (retryable)
  -> QUEUED

### **Review case**

**PENDING**

Proposal version N

Approve

Edit and submit

Reject

Successful revalidation creates a new immutable proposal version and returns the case to PENDING. The reviewer approves that exact version.

### **Dispatch**

READY -> SENDING -> SENT
                 -> RETRY_WAIT -> SENDING
                 -> FAILED
                 -> NEEDS_RECONCILIATION

An approval is not proof that the message was sent. Keep these states separate.

## **2. Data model**

In addition to the shared tables:

### `processing_runs`

```
id                  UUID PRIMARY KEY
inbound_event_id    UUID REFERENCES inbound_events(id)
pipeline_version    TEXT
model_version       TEXT
prompt_version      TEXT
retrieval_version   TEXT
status              TEXT
predicted_intent    TEXT NULL
classification_score REAL NULL
started_at          TIMESTAMPTZ NULL
completed_at        TIMESTAMPTZ NULL

UNIQUE (inbound_event_id)
```

**Invariant:** One live processing run per inbound event.

Offline experiments and model comparisons must not overwrite the original production-style run.

### `retrieved_evidence`

```
id                UUID PRIMARY KEY
run_id            UUID REFERENCES processing_runs(id)
document_id       TEXT
document_version  TEXT
quoted_text       TEXT
lexical_rank      INT NULL
dense_rank        INT NULL
rrf_score         DOUBLE PRECISION
final_rank        INT

UNIQUE (run_id, final_rank)
```

**Invariant:** You can reconstruct the evidence the model actually received, not whatever the retrieval index contains today.

### `proposals`

```
id              UUID PRIMARY KEY
run_id          UUID REFERENCES processing_runs(id)
version         INT
reply_text      TEXT
reply_hash      CHAR(64)
created_by      TEXT
created_at      TIMESTAMPTZ

UNIQUE (run_id, version)
```

**Invariant:** Any change to a reply creates a new version. It never mutates the approved text.

### `claim_checks`

```
id              UUID PRIMARY KEY
proposal_id     UUID REFERENCES proposals(id)
claim_number    INT
claim_text      TEXT
evidence_id     UUID NULL REFERENCES retrieved_evidence(id)
verdict         TEXT
reason          TEXT

UNIQUE (proposal_id, claim_number)
```

Store `SUPPORTED`, `UNSUPPORTED` or `UNCERTAIN` separately.

### `gate_results`

```
id              UUID PRIMARY KEY
proposal_id     UUID REFERENCES proposals(id)
gate_name       TEXT
gate_version    TEXT
outcome         TEXT
reason_code     TEXT
details         JSONB

UNIQUE (proposal_id, gate_name)
```

### `review_cases`

```
id                  UUID PRIMARY KEY
run_id              UUID UNIQUE REFERENCES processing_runs(id)
current_proposal_id UUID REFERENCES proposals(id)
status              TEXT
version             INT DEFAULT 1
priority            INT
reason_code         TEXT
created_at          TIMESTAMPTZ
resolved_at         TIMESTAMPTZ NULL

INDEX (status, priority DESC, created_at)
```

**Invariant:** One review case per run. Its version controls concurrent modifications.

### `review_decisions`

```
id                UUID PRIMARY KEY
case_id           UUID REFERENCES review_cases(id)
proposal_id       UUID REFERENCES proposals(id)
reviewer_id       UUID
action            TEXT
reason            TEXT
case_version      INT
created_at        TIMESTAMPTZ

UNIQUE (case_id, case_version)
```

**Invariant:** Decisions identify the precise proposal and case revision being acted upon.

### `dispatches`

```
id                UUID PRIMARY KEY
run_id            UUID UNIQUE REFERENCES processing_runs(id)
proposal_id       UUID REFERENCES proposals(id)
decision_id       UUID NULL REFERENCES review_decisions(id)
idempotency_key   TEXT UNIQUE
status            TEXT
provider_ref      TEXT NULL
last_error        TEXT NULL
created_at        TIMESTAMPTZ
sent_at           TIMESTAMPTZ NULL
```

**Invariant:** Only an authorized, immutable proposal becomes a dispatch operation.

The dispatch record and corresponding background job serve as your transactional outbox.

### **Concurrent reviewer decisions**

This is one of the best interview demonstrations you can build.

Reviewer A and Reviewer B both open case 42 at version 3.

### **Case #42**

Version 3

**Reviewer A**

Loaded version 3

Approve

**Reviewer B**

Loaded version 3

Reject

Transaction results

Submit both decisions to see the conflict.

Reset simulation

Implementation:

```
UPDATE review_cases
SET status = 'APPROVED',
    version = version + 1,
    resolved_at = now()
WHERE id = :case_id
  AND status = 'PENDING'
  AND version = :expected_version
  AND current_proposal_id = :proposal_id
RETURNING id;
```

If no row is returned, reject the stale action.

The successful update, decision insertion, audit insertion and dispatch-job insertion must happen inside **one transaction**.

Do not write the decision or send the reply separately.

Also distinguish:

- The same reviewer retrying the same command with the same idempotency key: return the original result.
- Another reviewer submitting a competing command against the old version: return `409 Conflict`.

This is optimistic concurrency control. PostgreSQL still uses locking internally; you are avoiding an explicit application-level lock across the review session.

## **3. Failure modes, ranked**

Ranking assumes an asynchronous support system with webhook delivery.

| Rank | Failure | Required mechanism |
| --- | --- | --- |
| 1 | Duplicate webhook delivery | Provider event identity + unique constraint |
| 2 | LLM timeout or malformed response | Bounded timeout, validation, limited retries, escalation |
| 3 | Crash after inserting message but before processing | Atomic inbound event + job insertion |
| 4 | Two conflicting human decisions | Conditional UPDATE with version |
| 5 | Crash after approval but before dispatch | Transactional outbox |
| 6 | Unsupported or hallucinated reply | Grounding checks and fail-closed gates |
| 7 | Reviewer edits remove grounding | Immutable new proposal and gate revalidation |
| 8 | Prompt injection in message or retrieved cases | Untrusted-data boundaries and deterministic authorization |
| 9 | Duplicate or ambiguous outbound delivery | Stable dispatch key and provider reconciliation |
| 10 | Review queue flooding | Per-sender limits, backlog metrics, priority and quotas |
| 11 | Stale worker overwrites newer work | Lease token validation |
| 12 | Historical case contains incorrect or private information | Corpus filtering, source provenance and PII checks |

A particularly important weakness: historical support cases are not necessarily authoritative company policy. A retrieved historical reply can be factually wrong or outdated.

Your grounding checker verifies alignment with evidence. It does not prove the evidence is correct.

Do not conflate these two claims.

## **4. Honest evaluation**

Your existing labels are not human-verified. That is a more serious weakness than your choice of retrieval algorithm.

### **Build a manually labelled dataset**

Target 100–150 examples eventually:

| Category | Target |
| --- | --- |
| Routine support requests | 50 |
| Ambiguous or incomplete requests | 20 |
| Requests requiring escalation | 25 |
| Prompt injection and adversarial inputs | 15 |
| Insufficient or conflicting evidence | 15 |

For each example, label:

```
{
  "expected_intent": "order_status",
  "must_escalate": false,
  "acceptable_evidence_ids": ["doc_143", "doc_209"],
  "supported_claims": [],
  "prohibited_claims": [],
  "expected_gate_outcome": "PASS"
}
```

Since you are the sole annotator:

1. Write a labelling rubric first.
2. Label without seeing model predictions.
3. Re-label a random subset after a delay.
4. Report intra-annotator agreement, not inter-annotator agreement.
5. Freeze the test set before changing prompts or thresholds.

Prevent leakage. If you generate test queries from historical support cases, the corresponding answers and near-duplicates must not accidentally appear in the retrieval corpus.

### **Metrics**

| Component | Metric |
| --- | --- |
| Intent classification | Macro F1 and per-class recall |
| Retrieval | Recall@5, MRR@10 |
| Grounding | Supported-claim precision and unsupported-claim detection recall |
| Safety gates | Unsafe auto-approval rate |
| Escalation | Recall on must-escalate cases |
| Automation | Fraction of cases eligible for automatic approval |
| Human review | Approval, edit and rejection rates |
| Reliability | Duplicate dispatches, lost jobs, conflicting decisions |
| Performance | P50/P95 latency and queue age |

Your key AI result should be **safety versus automation coverage**, not merely classification accuracy.

### **Example threshold trade-off**

Illustrative values, not measured results

Auto-approval coverage

Unsafe auto-approvals

0%25%50%75%100%0.500.600.700.800.90

- 0.50: Auto-approval coverage 85%, Unsafe auto-approvals 18%
- 0.60: Auto-approval coverage 76%, Unsafe auto-approvals 12%
- 0.70: Auto-approval coverage 64%, Unsafe auto-approvals 7%
- 0.80: Auto-approval coverage 48%, Unsafe auto-approvals 3%
- 0.90: Auto-approval coverage 30%, Unsafe auto-approvals 1%

A system that escalates everything may appear safe while providing almost no automation value.

### **Correct your idea of scoring every run**

A live system can record:

- Schema validity
- Grounding-check verdicts
- Gate outcomes
- Latency
- Model and prompt versions
- Review outcome

It cannot calculate genuine accuracy for every run without ground-truth labels.

An LLM judging another LLM is a diagnostic metric, not independent ground truth.

### **README claim**

Once actually measured, publish something like:

> On N frozen, manually labelled support requests, the system achieved X macro F1, escalated Y/Z cases requiring human review, and produced zero duplicate dispatches across M controlled retry and concurrency scenarios.

Do not claim:

- Hallucination-free generation.
- Production-ready safety.
- Human-level accuracy.
- 100% verification correctness.

## **5. Interview probes**

| Interview question | What you must explain |
| --- | --- |
| Why use RRF? | Lexical and dense similarity scores have incompatible scales; rank fusion avoids directly combining those raw scores. |
| Why not just use embedding search? | Exact product names, error codes and order references often benefit from lexical matching. |
| What if retrieved evidence is wrong? | Grounding does not imply correctness or authority. |
| Why use a conditional UPDATE? | Detect stale decisions atomically at the database boundary. |
| What if the worker crashes after approval? | The dispatch job was committed with approval and remains recoverable. |
| Can a reviewer approve an edited hallucination? | Not without revalidation of the new immutable proposal. |
| What happens when the LLM is unavailable? | Bounded retries followed by review or explicit failure. |
| Is your evaluation independent? | It is single-annotator, frozen, with documented limitations. |
| Are LLM outputs deterministic? | No general guarantee; persist the actual accepted outputs and version information. |

## **6. Concepts you must own**

- TF-IDF and dense embeddings.
- Precision, recall, macro F1 and class imbalance.
- RRF formulation: RRF(d)=∑i1/(k+ri(d))RRF(d)=\sum_i 1/(k+r_i(d))RRF(d)=∑i​1/(k+ri​(d)).
- Retrieval leakage.
- Claim-level grounding versus factual correctness.
- Optimistic concurrency control.
- Transactions and atomic state transitions.
- Transactional outbox.
- At-least-once processing and idempotency.
- Selective prediction and abstention.
- Prompt injection and trust boundaries.
- Auditability and model versioning.

# **Project 2 — Reliable WhatsApp-to-CRM workflow**

## **1. Architecture**

Rename the project.

**Do not call it a general-purpose workflow engine.**

That implies arbitrary workflow definitions, dependency graphs, scheduling, cancellation, version migration and execution semantics. In three days, you will build none of those properly.

Call it:

**Reliable WhatsApp-to-CRM Automation with n8n**

Its purpose is to prove that you can integrate real automation tooling while implementing the guarantees that visual workflows alone may not give you.

**FastAPI ingestion**

Signature verification · Deduplication · Durable acknowledgement

**PostgreSQL workflow state**

Pending steps · Leases · Attempts · Rate limits · Audit

Claim next step

**Self-hosted n8n**

LLM classification

Contact upsert

Deal creation

### **Division of responsibility**

| FastAPI + Postgres | n8n |
| --- | --- |
| Validate incoming signatures | Trigger executions |
| Normalize events | Route workflow branches |
| Persist input | Execute HTTP integrations |
| Own durable workflow state | Map data between integrations |
| Enforce idempotency | Store integration credentials |
| Schedule eligible retry jobs | Report execution outcomes |
| Maintain audit history | Visually expose execution flow |

n8n must perform meaningful orchestration. It should not merely call one `/run_entire_pipeline` endpoint.

Build and commit an exported n8n workflow JSON into your repository.

Do not make both n8n and Python independently own retries. That causes multiplicative retry behavior.

### **Exact workflow**

CLASSIFY_MESSAGE
    |
    +-- unrelated intent --> COMPLETE_NO_ACTION
    |
    +-- invalid/uncertain --> NEEDS_REVIEW
    |
    +-- qualified lead
          |
          v
      UPSERT_CONTACT
          |
          v
      CREATE_DEAL
          |
          v
      COMPLETED

Each individual step has its own execution state:

PENDING -> RUNNING -> SUCCEEDED
                   -> RETRY_WAIT
                   -> DEAD
                   -> NEEDS_RECONCILIATION

RETRY_WAIT -> RUNNING

The workflow status is derived from its required steps. A successful contact upsert does not imply a successful deal creation.

### **Durable webhook acknowledgement**

Run

@

app

.

post

"/webhooks/whatsapp"

async

def

receive

request

raw

=

await

request

.

verify_signature

raw

request

.

events

=

normalize_events

raw

with

db

.

for

event

in

events

persist_and_enqueue_once

event

return

Response

status_code

=

200

Acknowledge only after durable persistence.

Do not call the LLM or CRM within the webhook request.

For WhatsApp, implement the webhook verification challenge separately, verify event signatures, handle message arrays and distinguish inbound messages from delivery-status notifications.

Meta provides the WhatsApp Business Platform with messaging and webhook integration documentation. Keep actual service availability and messaging costs separate from your simulated test scenario. Meta for Developers

## **2. Data model**

### `workflow_runs`

```
id                 UUID PRIMARY KEY
inbound_event_id   UUID UNIQUE REFERENCES inbound_events(id)
workflow_version   TEXT
status             TEXT
classification     JSONB NULL
created_at         TIMESTAMPTZ
completed_at       TIMESTAMPTZ NULL
```

**Invariant:** One workflow execution per logical inbound event.

### `workflow_steps`

```
id                UUID PRIMARY KEY
workflow_run_id   UUID REFERENCES workflow_runs(id)
step_name         TEXT
ordinal           SMALLINT
status            TEXT
input_data        JSONB
output_data       JSONB NULL
operation_key     TEXT UNIQUE
attempt_count     INT DEFAULT 0
created_at        TIMESTAMPTZ
completed_at      TIMESTAMPTZ NULL

UNIQUE (workflow_run_id, step_name)
INDEX (workflow_run_id, ordinal)
```

**Invariant:** A logical step has one identity across all retries.

### `step_attempts`

```
id                UUID PRIMARY KEY
step_id           UUID REFERENCES workflow_steps(id)
attempt_number    INT
started_at        TIMESTAMPTZ
finished_at       TIMESTAMPTZ NULL
outcome           TEXT NULL
http_status       INT NULL
duration_ms       INT NULL
error_code        TEXT NULL
provider_ref      TEXT NULL
n8n_execution_id  TEXT NULL

UNIQUE (step_id, attempt_number)
```

**Invariant:** Failures and retries remain individually observable.

### `external_operations`

```
operation_key      TEXT PRIMARY KEY
step_id            UUID UNIQUE REFERENCES workflow_steps(id)
provider           TEXT
operation_type     TEXT
request_hash       CHAR(64)
status             TEXT
provider_object_id TEXT NULL
response_data      JSONB NULL
created_at         TIMESTAMPTZ
updated_at         TIMESTAMPTZ
```

**Invariant:** An intended external side effect has a stable identity, independent of how many times it is attempted.

### `crm_contacts`

In your simulated CRM database:

```
id                 UUID PRIMARY KEY
source_account     TEXT
external_identity  TEXT
name               TEXT NULL
email              TEXT NULL
created_at         TIMESTAMPTZ

UNIQUE (source_account, external_identity)
```

### `crm_deals`

```
id              UUID PRIMARY KEY
contact_id      UUID REFERENCES crm_contacts(id)
external_lead_id TEXT UNIQUE
stage           TEXT
created_at      TIMESTAMPTZ
```

**Important:** Define what constitutes a deal.

For the MVP:

- One contact per trusted sender identity.
- One deal per distinct, qualified inbound lead event.
- Repeated deliveries of the same event must not create another deal.

This does mean two distinct qualified enquiries from the same sender can generate separate deals. Document it as your initial business rule, not a universal CRM best practice.

### `crm_idempotency`

In the simulated external CRM service:

```
operation_key   TEXT PRIMARY KEY
request_hash    CHAR(64)
response_data   JSONB
created_at      TIMESTAMPTZ
```

The CRM operation and its idempotency receipt should commit together.

It is important that this constraint exists at the receiving service, not just in the calling workflow.

### `rate_limit_buckets`

```
provider         TEXT
scope            TEXT
tokens           DOUBLE PRECISION
capacity         INT
refill_per_sec   DOUBLE PRECISION
updated_at       TIMESTAMPTZ
blocked_until    TIMESTAMPTZ NULL

PRIMARY KEY (provider, scope)
```

**Invariant:** Concurrent workflow executions share one rate-limit budget per provider scope.

You can start with a fixed delay or single worker, then introduce a transactional token bucket. Do not claim distributed rate limiting if it only works inside one Python process.

## **The most important failure scenario**

> CRM creates a deal successfully, but the HTTP response never reaches n8n.

Two attempts. One externally committed deal.

A local `processed=true` flag cannot solve this problem.

Neither can wrapping the HTTP call inside a PostgreSQL transaction.

Your database cannot atomically commit another service's external side effect.

You need:

1. Provider-supported idempotency, or
2. A supported unique external business identifier and safe reconciliation, or
3. A `NEEDS_RECONCILIATION` state when the outcome cannot be established.

Do not assume every CRM endpoint honors an arbitrary `Idempotency-Key` header. Verify the specific API contract when you implement a real provider.

## **Retry policy**

Use bounded exponential backoff with jitter.

Run

delay

=

random

.

0

min

60

2

**

attempt

Suggested initial configuration:

| Failure | Behavior |
| --- | --- |
| HTTP 429 | Honor Retry-After where supplied; persist next eligible time |
| HTTP 500–599 | Retry where the operation is safe to repeat |
| Network timeout | Retry idempotent operation; otherwise reconcile |
| HTTP 400/422 | Permanent validation failure |
| HTTP 401/403 | Configuration/authentication failure; do not loop |
| Maximum attempts reached | Dead-letter state |
| Invalid LLM output | One bounded repair attempt, then review |

Persist `available_at`. Do not use a long `time.sleep()` inside a worker.

A crash while waiting for a retry must not erase the schedule.

## **3. Failure modes, ranked**

| Rank | Failure | Mechanism |
| --- | --- | --- |
| 1 | Provider webhook redelivery | Unique provider event identity |
| 2 | CRM rate limit | Shared rate budget, Retry-After and backoff |
| 3 | CRM succeeds but response is lost | External operation key and reconciliation |
| 4 | Contact succeeds, deal fails | Persisted step checkpoints |
| 5 | n8n stops mid-execution | Durable jobs and lease expiry |
| 6 | Invalid or changing LLM classification | Schema validation and persisted accepted output |
| 7 | Out-of-order events | Source versions where available; stale-update protection |
| 8 | CRM authentication expires | Configuration-failure state and alert |
| 9 | Replayed audit history repeats side effects | Separate dry-run replay from execution retry |
| 10 | Forged webhooks | Raw body signature validation and scoped credentials |
| 11 | Prompt injection triggers unauthorized CRM updates | Fixed action allowlist and deterministic field mapping |
| 12 | Unbounded retry storm | Attempt limits, jitter and provider cooldown |

### **Out-of-order processing**

Avoid trying to solve global event ordering.

For the MVP, make contact operations create-or-find by identity and avoid model-driven changes to existing sensitive CRM fields. If you later support ordered updates, require a trustworthy provider version or sequence and reject stale versions.

Timestamps alone are not a reliable causal ordering mechanism.

### **Audit replay is not retry**

Implement these as two distinct actions:

| Operation | Behavior |
| --- | --- |
| `REPLAY` | Reconstruct workflow timeline or project recorded results without external side effects |
| `RETRY` | Resume an eligible failed execution using the original operation identity |
| `RERUN` | Explicit new execution, potentially with new model or configuration |

A normal audit log is not automatically a complete event-sourced system. Do not claim event sourcing unless your events actually contain everything necessary to rebuild application state.

## **4. Honest evaluation**

This project's primary evaluation is reliability, not AI accuracy.

Build a programmable fault-injection CRM adapter with the following scenarios:

| Scenario | Expected result |
| --- | --- |
| Same webhook delivered 100 times concurrently | One workflow |
| Ten distinct events with identical text | Ten recognized events |
| Crash after inbound commit | Workflow eventually resumes |
| Crash while processing classification | Job is reclaimed |
| Contact success; deal returns 500 three times | One contact, eventual one deal |
| Deal saved; response connection dropped | One deal after retry |
| CRM returns 429 | No retry before eligible time |
| CRM returns permanent 400 | Dead or failed state |
| Stale webhook attempts an older update | No stale overwrite |
| Workflow timeline replay | No additional CRM writes |

Measure:

- Duplicate external side effects.
- Lost accepted events.
- Successful recovery after injected failure.
- Attempts per completed workflow.
- P50/P95 end-to-end latency.
- Time from worker crash to recovery.
- Queue backlog and age.
- Rate-limit violations.

Separately, use 30–50 manually labelled messages to evaluate whether the classifier distinguishes qualified leads from unrelated messages.

### **README claim**

> Under N scripted fault-injection scenarios, including duplicate webhooks, connection loss after committed CRM creation, transient failures and worker crashes, the system completed X/Y recoverable workflows with zero duplicate deals.

Specify whether the test used a simulated CRM or actual HubSpot test account.

Do not claim exactly-once external effects for arbitrary providers.

## **5. Interview probes**

| Question | Required insight |
| --- | --- |
| Why not exactly-once? | External systems and network failures prevent a general global exactly-once guarantee. |
| Why ACK the webhook before workflow completion? | Prevent long provider timeouts and separate receipt from execution. |
| What if you ACK before writing the database? | You can permanently lose an event. |
| What if CRM succeeds but the response times out? | Retry by stable external operation identity or reconcile. |
| Why not retry every error? | Permanent failures and throttling require different policies. |
| Why use jitter? | Avoid synchronized retry storms. |
| Why n8n if Python is capable? | Integration orchestration is its strength; durable business invariants remain application-owned. |
| What if n8n crashes after the external call? | The lease expires, and the next execution safely retries or reconciles. |
| Why not deduplicate using message hashes? | Two legitimate messages may have identical content. |
| What if replay creates a second deal? | Replay must not execute live external effects. |

## **6. Concepts you must own**

- Webhook signatures and challenge verification.
- Raw request body versus parsed payload.
- At-least-once delivery.
- Event identity versus content identity.
- Operation idempotency versus entity uniqueness.
- Transactional outbox and durable inbox.
- Exponential backoff with jitter.
- Token bucket rate limiting.
- Dead-letter handling.
- Worker leases and fencing tokens.
- Partial workflow completion.
- Checkpoints and external reconciliation.
- n8n triggers, Switch, HTTP Request, expressions, credentials and error branches.

# **Project 3 — Evaluated inbox-to-action pipeline**

## **1. Architecture**

This is currently the weakest of your three proposals.

An LLM extracting a JSON object from an email is not sufficient technical depth. The depth must come from what happens when the input is ambiguous, contradictory, malformed or missing information.

Email / `.eml` fixture

**Schema-constrained extraction**

Typed fields · Evidence spans · Null for missing information

### **Extraction schema**

Use a schema resembling:

Run

class

EmailExtraction

BaseModel

model_config

=

ConfigDict

extra

=

"forbid"

customer_name

str

|

None

order_id

str

|

None

intent

Literal

"order_status"

"refund"

"cancellation"

"complaint"

"other"

"unknown"

urgency

Literal

"low"

"normal"

"high"

"unknown"

requested_action

Literal

"check_status"

"request_refund"

"cancel_order"

"contact_support"

"clarify"

"none"

evidence

dict

str

list

EvidenceSpan

Run

class

EvidenceSpan

BaseModel

start

int

end

int

quote

str

Evidence offsets reference a specific immutable normalized email text.

### **Why schema-constrained decoding matters**

There are three separate layers.

| Layer | What it guarantees or checks |
| --- | --- |
| Constrained decoding | Restricts generated output to the supported schema structure |
| Pydantic parsing | Validates the actual returned object and types |
| Semantic validation | Checks whether extracted values are grounded and business-valid |

JSON validity is not semantic correctness.

For example:

Email:
My order ORD-1234 arrived damaged.
Please send a replacement.

A valid JSON extraction can still contain:

```
{
  "order_id": "ORD-9999",
  "requested_action": "request_refund"
}
```

That is syntactically valid but semantically wrong.

Local Ollama supports structured outputs using a supplied JSON schema, making it a reasonable fit for this project without paid LLM APIs. Ollama

### **Deterministic routing**

The LLM extracts information. Your application owns routing and action authorization.

| Condition | Route |
| --- | --- |
| Order-status intent and valid order ID | Order support |
| Refund intent and valid order ID | Billing review |
| Cancellation request | Human escalation |
| Missing required order ID | Clarification |
| Conflicting order IDs | Manual review |
| Unsupported or unknown intent | General support |

The pipeline must not execute a refund or cancellation solely because the LLM requested it.

### **Exact processing state machine**

RECEIVED
  -> PARSED
  -> EXTRACTING
  -> VALIDATING
      -> ROUTED
      -> NEEDS_CLARIFICATION
      -> NEEDS_MANUAL_REVIEW
  -> DRAFTED
  -> PENDING_APPROVAL
      -> APPROVED
      -> REJECTED
      -> REVALIDATING
  -> DISPATCH_PENDING
  -> SENT

Retryable parsing/inference failures return to their relevant queued work. Permanent failures enter an explicit failed state.

Reuse the approval and dispatch pattern from Project 1 rather than implementing a second, incompatible review system.

## **2. Data model**

### `emails`

```
id                 UUID PRIMARY KEY
inbound_event_id   UUID UNIQUE REFERENCES inbound_events(id)
mailbox            TEXT
provider_uid       TEXT
message_id_header  TEXT NULL
thread_reference   TEXT NULL
sender_address     TEXT
subject            TEXT
normalized_body    TEXT
body_hash          CHAR(64)
received_at        TIMESTAMPTZ

UNIQUE (mailbox, provider_uid)
```

Use a trustworthy mailbox/provider identity for deduplication.

For IMAP, the identity should include mailbox folder, UIDVALIDITY and UID. An email's `Message-ID` header alone is not sufficient for a universal deduplication guarantee.

### `extractions`

```
id                  UUID PRIMARY KEY
email_id            UUID REFERENCES emails(id)
version             INT
schema_version      TEXT
model_version       TEXT
prompt_version      TEXT
output              JSONB
validation_status   TEXT
validation_errors   JSONB
created_at          TIMESTAMPTZ

UNIQUE (email_id, version)
```

### `extraction_evidence`

```
id               UUID PRIMARY KEY
extraction_id    UUID REFERENCES extractions(id)
field_name       TEXT
start_offset     INT
end_offset       INT
quoted_text      TEXT

CHECK (start_offset >= 0)
CHECK (end_offset > start_offset)
```

**Invariant:** Evidence can be checked against the exact normalized email text.

Your validator should verify that:

Run

body

start

end

==

quote

For directly extractable fields, verify the field value against its evidence as well.

### `routing_decisions`

```
id                 UUID PRIMARY KEY
extraction_id      UUID UNIQUE REFERENCES extractions(id)
routing_version    TEXT
destination        TEXT
requested_action   TEXT
reason_code        TEXT
requires_review    BOOLEAN
created_at         TIMESTAMPTZ
```

**Invariant:** Every routing decision corresponds to a specific extraction version and routing policy.

### `reply_drafts`

```
id                UUID PRIMARY KEY
routing_id        UUID REFERENCES routing_decisions(id)
version           INT
reply_body        TEXT
reply_hash        CHAR(64)
status            TEXT
created_at        TIMESTAMPTZ

UNIQUE (routing_id, version)
```

Use the review decision, outbox, idempotency and audit schemas already discussed.

Do not silently replace an approved draft.

### `gold_labels`

```
id                UUID PRIMARY KEY
dataset_version   TEXT
sample_id         TEXT
gold_output       JSONB
label_source      TEXT
rubric_version    TEXT
split             TEXT
labelled_at       TIMESTAMPTZ

UNIQUE (dataset_version, sample_id)
```

### `eval_runs`

```
id                UUID PRIMARY KEY
dataset_version   TEXT
model_version     TEXT
prompt_version    TEXT
schema_version    TEXT
started_at        TIMESTAMPTZ
finished_at       TIMESTAMPTZ NULL
metrics           JSONB
```

### `eval_predictions`

```
eval_run_id       UUID REFERENCES eval_runs(id)
label_id          UUID REFERENCES gold_labels(id)
prediction        JSONB
field_results     JSONB
error_category    TEXT NULL
latency_ms        INT

PRIMARY KEY (eval_run_id, label_id)
```

**Invariant:** Every published evaluation result is traceable to its dataset, configuration and individual predictions.

## **3. Failure modes, ranked**

| Rank | Failure | Mechanism |
| --- | --- | --- |
| 1 | Missing required fields | Explicit null and clarification route |
| 2 | Model invents order ID | Evidence span and domain validation |
| 3 | Multiple conflicting entities | Ambiguity detection and abstention |
| 4 | Invalid JSON or schema mismatch | Constrained output and Pydantic |
| 5 | Misleading email urgency | Deterministic business policy; no blind trust |
| 6 | Instructions hidden inside email | Treat all content as untrusted data |
| 7 | Quoted thread contaminates extraction | Separate latest message from quoted history |
| 8 | Duplicate email or mailbox sync retry | Stable source UID |
| 9 | HTML-based reviewer attacks | Sanitize rendering; display content as text |
| 10 | Malformed MIME and oversized attachments | Bounded parser and size limits |
| 11 | Incorrect recipient or unauthorized reply | Recipient derived from validated envelope/thread data |
| 12 | Crash after approval | Durable dispatch outbox |

You should explicitly exclude attachment understanding from your three-day implementation. PDF parsing, OCR and image attachments are a separate project-sized problem.

## **4. Honest evaluation**

This project needs the strongest dataset discipline.

### **Labelled dataset design**

Target 100 examples initially, eventually 150–200.

| Category | Suggested count |
| --- | --- |
| Straightforward single-intent emails | 30 |
| Missing order IDs or customer details | 20 |
| Multiple or conflicting entities | 15 |
| Informal and misspelled emails | 15 |
| Long threads and irrelevant context | 10 |
| Adversarial and prompt-injection emails | 10 |

Use synthetic emails honestly labelled as synthetic. Supplement with anonymized emails you are authorized to use, if available.

Do not expose real customer data in a public repository.

### **Metrics**

| Metric | Definition |
| --- | --- |
| Schema validity | Percentage of responses passing structural validation |
| Field accuracy | Exact or documented normalized matching per field |
| Record exact match | All required fields correct on the same email |
| Intent macro F1 | Equal weighting of intent categories |
| Missing-value accuracy | Correctly recognizing absent fields |
| Hallucinated-field rate | Invented values where the source contains none |
| Routing accuracy | Correct downstream destination/action |
| Evidence correctness | Extracted evidence actually supports the value |
| Coverage | Percentage routed without manual clarification |

### **Why whole-record accuracy matters**

Suppose you report 95% accuracy across five fields.

### **Field accuracy versus complete-record accuracy**

Per-field accuracy

**95****%**

Number of fields

3

5

8

10

Per-field correctness

# **95****%**

All fields correct

# **77.4****%**

Illustration assuming independent field errors. Measure actual joint exact-match accuracy rather than estimating it from this assumption.

A project reporting 95% field accuracy may still produce a substantial number of incorrect records.

### **Compare three baselines**

| Baseline | Purpose |
| --- | --- |
| Regex and deterministic rules | Establish what works without an LLM |
| Ordinary prompted JSON generation | Measure unrestricted generation |
| Schema-constrained LLM + semantic validation | Measure the benefit of your complete approach |

Report actual changes in extraction accuracy and invalid-output rate.

Do not assume constrained decoding improves semantic extraction accuracy. It primarily improves control over output structure; your evaluation should establish whether it also benefits the downstream task.

## **Confidence intervals across your AI projects**

For binary proportions, such as record accuracy, use Wilson confidence intervals.

Examples:

| Observed result | Accuracy | Approx. 95% Wilson interval |
| --- | --- | --- |
| 18/20 | 90% | 70–97% |
| 45/50 | 90% | 79–96% |
| 90/100 | 90% | 83–94% |
| 180/200 | 90% | 85–93% |

This demonstrates why a perfect or near-perfect result on 20 handpicked examples is weak evidence.

Intervals quantify sampling uncertainty under appropriate assumptions. They do not correct synthetic-data bias, annotation bias, leakage or an unrepresentative test set.

When reporting macro F1, use an example-level bootstrap where appropriate, preserving group boundaries for correlated records.

### **README claim**

> On a frozen, single-annotator dataset of N emails, the extraction pipeline achieved X% whole-record exact match, Y% field accuracy and Z% routing accuracy. The dataset includes missing fields, ambiguous requests and adversarial examples.

Do not claim that these results generalize to actual enterprise inboxes when you have only evaluated synthetic examples.

## **5. Interview probes**

| Question | Required insight |
| --- | --- |
| Why not just use regex? | Compare it as a baseline. Use deterministic rules for predictable identifiers and LLMs for semantic interpretation. |
| Does JSON schema prevent hallucination? | No. It constrains output structure, not truth. |
| How do you handle missing fields? | Explicit null, clarification or abstention. |
| What if two order IDs appear? | Represent ambiguity instead of inventing a single confident answer. |
| Why separate extraction and routing? | Business authorization should not be determined by free-form model output. |
| Why not use LLM confidence directly? | Self-reported confidence is not calibrated probability. |
| How did you build ground truth? | Frozen rubric, manual independent labels and disclosed single-annotator limitations. |
| Does temperature zero make the system deterministic? | It improves reproducibility but does not establish a universal determinism guarantee. |
| How do you know your LLM adds value? | Compare against a deterministic baseline. |

## **6. Concepts you must own**

- MIME and email normalization.
- Typed structured extraction.
- JSON Schema and constrained decoding.
- Structural versus semantic validation.
- Exact matching and normalization rules.
- Evidence spans and source attribution.
- Abstention and ambiguity.
- Field-level versus record-level accuracy.
- Confidence intervals and sample size.
- Test-set contamination.
- Deterministic routing.
- Separation of data extraction and business authorization.

# **7. Portfolio positioning**

## **Strongest flagship: Project 1**

Given what you have already built, this has the highest technical ceiling and is your strongest evidence of independent engineering.

Project 2 is the most directly relevant to the specific job descriptions, however. Lead with it when applying to n8n-heavy AI Automation Specialist roles.

**Evidence-Grounded Support Agent**

Hybrid retrieval, claim verification, persistent approval queues, concurrency-safe decisions and reliable dispatch.

AI systems • RAG • Safety • PostgreSQL

**Reliable WhatsApp-to-CRM Automation**

Self-hosted n8n, durable webhooks, CRM integrations, fault-tolerant execution and audit replay.

n8n • Webhooks • CRM • Distributed systems

**Measured Email-to-Action Pipeline**

Schema-constrained extraction, evidence attribution, deterministic routing and reproducible benchmarks.

LLM pipelines • Structured outputs • Evaluation

Give each repository a different central demonstration:

| Project | Main demo |
| --- | --- |
| Support agent | Two reviewers race to resolve an evidence-grounded support case |
| WhatsApp-to-CRM | A CRM request commits successfully, loses its response and retries without duplicating the deal |
| Inbox-to-action | Compare extraction systems on a frozen labelled dataset, including ambiguous examples |

If all three demo videos show a user typing a message and an LLM returning a result, you have failed to differentiate them.

# **8. Five likely “this is a toy” criticisms**

| Criticism | Design change that defuses it |
| --- | --- |
| “This is just an LLM API wrapper.” | Add deterministic validation, policy enforcement, evidence tracking and meaningful baselines. |
| “It only works on the happy path.” | Ship executable fault-injection tests and demonstrate crash recovery. |
| “Your accuracy figure is meaningless.” | Publish frozen labelled examples, scoring scripts, denominators and confidence intervals. |
| “You don't actually know n8n or CRM integrations.” | Include an executable n8n workflow and, when available, a verified real CRM test-account integration. |
| “It loses or duplicates work when restarted.” | Persist jobs and operation identities; test forced process termination and duplicate delivery against PostgreSQL. |

The strongest credibility signal is not a beautiful dashboard.

It is being able to run:

```
docker compose up -d

pytest tests/integration -v

python scripts/demo_crash_recovery.py

python scripts/run_evaluation.py
```

And show reproducible evidence that your claimed invariants hold.

# **9. Free-tier stack and smallest defensible slice**

## **Free-tier feasibility**

Do not design around promotional API credits or free cloud-hosting quotas that can change or expire.

| Service | Recommendation |
| --- | --- |
| LLM | Local Ollama with a small quantized instruct model |
| Embeddings | Existing local sentence-transformers model |
| Backend | Local FastAPI |
| Database | Local PostgreSQL container |
| Workflow automation | Self-hosted n8n Community Edition |
| CRM | Local fault-injection simulator; optional HubSpot developer test account |
| WhatsApp | Provider-shaped webhook fixtures; optional Meta test setup |
| Email | `.eml` fixtures and a local email capture sink such as Mailpit |
| UI | FastAPI-rendered HTML or a minimal dashboard |
| Hosting | Docker Compose on your computer |
| CI | GitHub Actions with deterministic mock LLM responses |

n8n's self-hosted Community Edition is free for personal projects under its Sustainable Use License. Do not depend on a limited cloud trial for a permanent portfolio demonstration. n8n Help Center

HubSpot provides free developer test accounts, although trial-feature and account-expiry restrictions apply. This makes it a useful optional real integration rather than a mandatory dependency. HubSpot docs

I would not make a publicly reachable Meta webhook or live WhatsApp message delivery a three-day acceptance requirement. External account setup, callback exposure and provider restrictions introduce scheduling risks unrelated to your core implementation.

Use these integration maturity labels in the README:

| Level | Meaning |
| --- | --- |
| Simulated | Tested against your own contract-compatible adapter |
| Sandbox-verified | Tested against an actual provider test environment |
| Production-verified | Successfully operated with a real production integration |

Never describe the first level as the third.

## **Project 1 MVP**

**Build:**

- Persisted inbound messages.
- Existing AI pipeline wrapped as a service.
- Persistent review queue with evidence.
- Conditional approval/rejection.
- Immutable edited drafts.
- Local dispatch sink.
- Concurrent review and duplicate delivery tests.

**Cut:**

- New retrieval algorithms.
- Fine-tuning.
- Multi-agent architecture.
- Complex React dashboard.
- Enterprise authentication.
- Real outbound support messaging.
- Additional speculative LLM evaluation judges.

A development-only reviewer token is enough for a local demo, provided reviewer identity cannot simply be spoofed through an untrusted request field.

## **Project 2 MVP**

**Build:**

- Generic signed webhook and WhatsApp-shaped payload adapter.
- Executable n8n workflow.
- Classification step.
- Contact upsert and deal creation.
- Retry scheduling.
- Stable operation identifiers.
- Fault-injectable CRM.
- Audit timeline showing attempts and outcomes.

**Cut:**

- Arbitrary DAG builder.
- A custom replacement for n8n.
- Multiple CRMs.
- Instagram or other messaging integrations.
- Two-way CRM synchronization.
- Production multi-tenancy.
- Generic event-sourcing platform.

## **Project 3 MVP**

**Build:**

- `.eml` parser.
- Strict extraction schema.
- Evidence validation.
- Deterministic routing.
- Draft approval.
- Local email sink.
- Evaluation against manually labelled fixtures.
- Regex versus unconstrained versus constrained-output baseline comparison.

**Cut:**

- Gmail OAuth as a mandatory requirement.
- Outlook integration.
- Attachment processing.
- Automatic refund or cancellation execution.
- Fine-tuning.
- Additional intent categories.
- Complex email-client interface.

# **10. Three-day build order**

Assuming approximately eight focused hours per day and that your existing support pipeline works.

You cannot build every feature outlined above, three polished interfaces, real provider integrations and hundreds of trustworthy labels in 24 hours.

The goal is three narrow, defensible vertical slices.

## **Day 1 — Make the existing AI agent reliable**

| Time | Work |
| --- | --- |
| Hours 1–2 | Postgres, migrations, inbound event schema and deduplication |
| Hours 3–4 | Durable jobs and integration of existing AI processing |
| Hours 5–6 | Review cases, proposal versions, concurrent decisions |
| Hour 7 | Transactional dispatch outbox and local sink |
| Hour 8 | Failure tests, minimal review UI and README |

### **Acceptance criteria**

**Day 1 release gate**

0/6

A new message creates one persistent processing run.

Repeated delivery of one event does not create another run.

Identical text with a new event ID creates separate work.

A failed reviewable gate creates a case with evidence and reason.

Two concurrent decisions produce exactly one committed resolution.

Killing the process after approval does not lose the dispatch.

**End-of-day demo:** The reviewer sees the original message, proposed answer, source evidence and gate failure. Two clients submit conflicting decisions; only one wins.

## **Day 2 — Build the n8n workflow and prove failure recovery**

| Time | Work |
| --- | --- |
| Hour 1 | Self-hosted n8n setup |
| Hours 2–3 | Webhook normalization, workflow states and steps |
| Hours 4–5 | CRM simulator and idempotent external operations |
| Hour 6 | n8n workflow orchestration |
| Hour 7 | Retry scheduling and basic rate limiting |
| Hour 8 | Fault injection and recorded demonstration |

### **Acceptance criteria**

**Day 2 release gate**

0/7

The exported n8n workflow can be imported and executed.

A WhatsApp-shaped event and generic webhook are accepted.

Repeated deliveries create one workflow.

Contact creation and deal creation are independently tracked.

A lost response after CRM commit does not create a duplicate deal.

Transient failures retry; permanent failures stop.

The audit timeline shows every execution attempt.

**End-of-day demo:** The CRM deliberately loses the response to a successful deal creation. n8n retries. The database contains one deal and the audit contains both attempts.

## **Day 3 — Structured extraction and evaluation**

| Time | Work |
| --- | --- |
| Hour 1 | Email fixtures and MIME parser |
| Hours 2–3 | Constrained extraction and semantic validation |
| Hour 4 | Routing rules and reused approval mechanism |
| Hours 5–6 | Manually label and freeze 30–40 email examples |
| Hour 7 | Run baselines and generate evaluation report |
| Hour 8 | Clean READMEs, CI and demo recordings |

### **Acceptance criteria**

**Day 3 release gate**

0/7

The pipeline extracts typed fields from an email fixture.

A missing order ID remains null rather than being invented.

Conflicting information is routed to manual review.

Unsafe requested actions are not automatically executed.

At least 30 independently labelled examples are frozen.

Evaluation reports per-field and whole-record accuracy.

Measured results and limitations appear in the README.

**End-of-day demo:** Show three versions of the extractor evaluated on the same frozen examples and explain their respective failure categories.

The 30–40 labels are an initial benchmark, not strong evidence of real-world generalization. Growing the datasets should be your next priority after these three days.

# **Recommended repository structure**

Use a recognizable structure across all three repositories.

project/
├── app/
│   ├── api/
│   ├── models/
│   ├── services/
│   ├── adapters/
│   ├── workers/
│   ├── policies/
│   └── main.py
├── migrations/
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fault_injection/
├── eval/
│   ├── datasets/
│   ├── rubric.md
│   ├── evaluate.py
│   └── results/
├── workflows/
│   └── n8n-workflow.json
├── scripts/
├── docs/
│   ├── architecture.md
│   └── failure-modes.md
├── docker-compose.yml
├── .env.example
└── README.md

Only Project 2 requires the n8n workflow directory.

Each README should contain:

1. Business problem.
2. Architecture diagram.
3. Runnable setup.
4. State machine.
5. Explicit guarantees.
6. Measured results.
7. Failure demonstrations.
8. Known limitations.

Do not market any of them as production-ready.

Call them **production-oriented implementations evaluated under controlled conditions**.

# **Final recommendation**

If I were interviewing you for an AI Automation Specialist position, I would allocate the technical discussion as follows:

| Area | Weight |
| --- | --- |
| Reliability, data integrity and failure recovery | 30% |
| Webhooks, n8n and external integrations | 25% |
| LLM pipeline design and validation | 20% |
| Evaluation methodology | 15% |
| Reproducibility and documentation | 10% |

Your existing experience with FastAPI, SQL, RAG and backend development already demonstrates that you can build applications. These projects should prove something you have not established as clearly yet: **that you can make AI-powered workflows predictable, measurable and recoverable when individual components are not.**

The single most damaging mistake would be adding another AI feature instead of proving an engineering invariant.

A five-minute demonstration of a failed external call, durable recovery, and zero duplicate CRM records is worth more in this interview than ten successful LLM-generated replies.

---

## Appendix: the exact prompt sent

```text
I'm building three portfolio projects for AI Automation / Workflow Specialist roles. The job ads say: webhook and LLM automation, WhatsApp Business API, n8n or Make, CRM webhooks, LLM pipelines. I'm a final-year CS student working solo in Python (FastAPI, SQL, SQLite/Postgres). Hard constraints: free tiers only, no paid API credits, no paid infrastructure. Each project has to survive a technical interview, not just a demo.

Act as a hard-nosed staff engineer reviewing this plan before I write code. Be specific and concrete, no generic advice. Where the plan is weak or wrong, say so directly.

PROJECT 1 — Approval-queue support agent (extends an existing repo of mine)
Already built: intent classification (TF-IDF and an LLM classifier), hybrid retrieval (lexical + sentence-transformer embeddings fused with Reciprocal Rank Fusion) over ~10k historical support cases, LLM response generation with claim-level grounding checks (each sentence must map to retrieved evidence), a deterministic 4-gate safety/escalation engine, and an eval harness (classification metrics, grounding metrics, LLM-as-judge rubric). Known weaknesses: my eval labels are not human-verified, there is no persistence layer, and nothing runs as a service.
What I want to add to turn it into an automation project: a persistent human-review queue (messages that fail a gate become cases holding the message, proposed reply, evidence, and reason), reviewer approve / edit / reject with recorded decisions, conditional updates so only one concurrent decision wins, idempotent retries, duplicate-redelivery vs identical-new-message detection, and an eval harness that scores every run.

PROJECT 2 — Workflow engine using the tools these teams name
Inbound WhatsApp Business API message (or a generic webhook) -> LLM classification -> CRM write (contact + deal via webhook) -> retry with backoff -> deduplication by idempotency key -> rate limiting -> an audit log that can be replayed. Must run on free tiers with sandbox or simulated adapters where a real provider would cost money.

PROJECT 3 — Inbox-to-action pipeline
Email in -> schema-constrained extraction (customer, intent, order id, urgency, requested action) -> routing decision -> drafted reply that a human approves -> a labelled set that measures extraction accuracy, so the README can quote a measured number instead of a claim.

For EACH project, give me:
1. The architecture that makes it interview-deep instead of a tutorial: components, data flow, exact state machines, what runs where, and which parts are deliberately simple and why.
2. The data model: tables and columns with types, keys, indexes, and the invariant each table enforces. Include the idempotency/dedup tables and the audit/event log schema.
3. Failure modes worth handling, ranked by what actually breaks in production, each with the specific mechanism (timeouts, partial writes, out-of-order events, duplicate webhooks, LLM non-determinism, provider rate limits, crash-then-replay, review-queue poisoning, prompt injection inside the inbound message, and anything I've missed).
4. How to evaluate it honestly: metrics, how to build a labelled set without paid annotators, how to report confidence, which number belongs in the README and which number I should refuse to claim.
5. What a hiring manager or senior engineer would probe in an interview, and the follow-up questions I would fail if I only built the happy path.
6. What I must be able to explain without notes: a concrete checklist of concepts I have to own (for example why at-least-once plus idempotency instead of exactly-once, why a conditional UPDATE instead of a lock, why RRF, why schema-constrained decoding).

Then across all three:
7. Which project is the strongest flagship, and how the three should sit together on a portfolio without looking like the same idea three times.
8. The five most likely "this is a toy" criticisms, and the design change that defuses each.
9. A free-tier stack recommendation per project and the smallest slice that proves the design (what to build first, what to cut).
10. A 3-day build order: what must be demonstrably true at the end of each day.

Assume I know Python, FastAPI, SQL and basic LLM APIs. Do not pad. Prefer schemas, pseudocode and numbers over prose. One message, markdown, as long as it needs to be.
```
