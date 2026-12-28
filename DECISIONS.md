# Decision log

One commit per decision, in the order the decisions were taken. Each entry records the
decision, the reason, and the source it came from. Code changes follow in their own
commits.

## D1 - PostgreSQL is the system of record for Projects 1 and 2

Use PostgreSQL, not SQLite, for the concurrency-critical parts of Project 1 and Project 2.

Reason: the whole point of these two projects is proving behaviour under concurrent
reviewers, duplicate webhooks and crash recovery. Conditional UPDATE ... WHERE
state = 'PENDING', unique partial indexes, SELECT ... FOR UPDATE SKIP LOCKED and
transactional audit writes are the mechanisms being demonstrated. SQLite serialises
writers, so the same tests would prove nothing about the design. SQLite stays
acceptable only for throwaway local scripts.

## D2 - Split gate outcomes into PASS, REVIEW_REQUIRED and HARD_BLOCK

Replace "any gate failed -> human review" with three outcomes.

Reason: an ordinary Approve button must not be able to authorise every failure. An
uncertain intent is a fair candidate for review; a possible disclosure of another
customer's data is not something a reviewer should be able to click through. PASS is
eligible for auto-approval under policy, REVIEW_REQUIRED may be approved or corrected
by a human, HARD_BLOCK cannot be dispatched by ordinary approval at all.

## D3 - Project 1 v1 disables real sending; dispatch goes to a local sink

No live outbound channel in the first release. Every approved dispatch is written to a
local sink adapter (a table plus a file) that stands in for the email or helpdesk API.

Reason: the project is about reliable, auditable automation, and a real send to a real
customer cannot be undone. A sink proves the same state machine, retry and idempotency
paths without spending money or risking an unintended message to a stranger.

## D4 - Project 1 scope is operational reliability, not more AI

The existing pipeline (classification, hybrid retrieval with RRF, grounded generation,
gate checks, eval harness) is kept as-is. New work is persistence, the review queue,
concurrent decisions, dispatch, retries and audit.

Reason: the review's finding, and the honest read of the repo, is that the AI side is
already the strongest part and the missing half is everything around it. Adding another
model feature would not answer the interview question this project exists to answer.

## D5 - Webhooks are acknowledged only after durable persistence

In Project 2 the webhook handler verifies the signature, normalises events, and inside
one transaction persists each event once and enqueues a job; it returns 200 after that
commit. No LLM call and no CRM call happens inside the request.

Reason: an upstream provider retries anything it does not see acknowledged, and a slow
request is indistinguishable from a lost one. Doing the work later, from a durable row,
is what makes at-least-once delivery survivable; doing it inside the request makes
timeouts create duplicates.

## D6 - Project 2 uses real n8n for orchestration

Self-hosted n8n (free, community edition) drives the workflow steps; a small FastAPI
service owns the durable state, idempotency keys and the audit log.

Reason: the roles name n8n or Make explicitly, and a hand-written Python orchestrator
does not demonstrate that tool. n8n alone cannot prove crash recovery or exactly-once
CRM writes, so the durable core stays in code and n8n calls it.

## D7 - Project 3 is evaluation-first

Build the labelled set, the extraction schema, the abstention rule and the scoring
harness before any reply drafting polish. The README number comes from that harness.

Reason: email-to-action with an LLM is a tutorial until it can say how often it is
right, on which fields, and when it refuses. Whole-record accuracy is the headline
metric because a record with one wrong field is a wrong record.

## D8 - Local or free-tier inference only; no paid credits

Every model call in these projects goes through an adapter with a local Ollama backend
as the default and a free-tier hosted backend as an option. No paid API credits, no
paid infrastructure.

Reason: the owner's constraint for this build, and it keeps the demo reproducible by
anyone who clones the repo. The adapter also makes the eval harness able to run a
deterministic stub model in CI.

## D9 - Every README number comes from a reproducible run with a confidence interval

No number goes into a README unless an eval command in the repo produced it, on a
dataset in the repo, with the sample size and interval printed alongside it. Failures
and the bad numbers stay in.

Reason: the previous project's weakest claim was an unverified accuracy figure. A
measured 78% with an interval is worth more in an interview than an unmeasured 95%,
and it cannot be taken apart by one follow-up question.

## D10 - Intent gate threshold set at 0.22 from the coverage/precision curve

Auto-answer only when the intent model's top probability is at least 0.22. Measured
out-of-fold on the 175 adjudicated messages (scripts/eval_real_pipeline.py):

| threshold | coverage | accuracy of auto-answered |
| --- | --- | --- |
| 0.10 | 100.0% | 61.1% [53.8-68.1] |
| 0.15 | 71.4% | 76.0% [67.8-82.6] |
| 0.18 | 49.7% | 86.2% [77.4-91.9] |
| 0.22 | 33.1% | 93.1% [83.6-97.3] |
| 0.30 | 18.3% | 100.0% [89.3-100.0] |

Reason: a wrong auto-answer costs more than a review, so the threshold sits where a
wrong auto-answer stays under roughly one in fourteen while a third of traffic still
clears without a human. The number is a measured choice, not a guess, and the table
is reproducible from the repo.
## D11 - The internal hop uses a service token; the provider hop keeps HMAC

n8n's Code node runs in a task-runner sandbox that disallows `require('crypto')` and does
not expose a `crypto` global, so a workflow cannot compute Meta's HMAC over the body.

So the engine accepts either proof, and the caller decides which one applies:

| Caller | Proof |
| --- | --- |
| A provider calling `/webhooks/whatsapp` directly | `x-hub-signature-256`, HMAC over the raw body |
| The internal orchestrator (n8n) calling it from inside the deployment | `x-automation-token`, compared in constant time against `AUTOMATION_TOKEN` |

Reason: the alternative was leaving n8n unable to call the engine, or replacing the
provider's signature check with a token for everyone. Naming which caller uses which proof
keeps the provider path exactly as it was, and it is the split a real deployment has: the
edge verifies the provider, the internal network carries a service credential.
