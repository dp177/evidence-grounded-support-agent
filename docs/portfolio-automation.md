# Three automation projects, and what each one proves

Written for applications to AI automation / workflow roles. Every number below was
produced by a command in the repo it belongs to; nothing here is projected.

## 1. Evidence-grounded support agent with an approval queue
`dp177/evidence-grounded-support-agent` - `automation/`

**What it proves:** that a model's output can be made safe to act on. Messages arrive
durably, the pipeline runs in a worker, gate outcomes decide auto-approve, human review or
an un-approvable block, reviewer edits create immutable proposal versions, dispatch is
idempotent, and every state change is in an append-only audit log.

**Measured:** 14-way intent accuracy 61.1% [53.8-68.1] out of fold on 175 adjudicated
messages; at the calibrated gate threshold 33.1% of traffic auto-answers at 93.1% accuracy
[83.6-97.3]. 18 tests against real PostgreSQL, including eight concurrent reviewers
producing exactly one winner.

**The line to say:** "the AI part was already there; I built the part that makes it safe to
run."

## 2. WhatsApp-to-CRM workflow engine with n8n
`automation-workflow-engine` (local)

**What it proves:** integration work under failure. A webhook is acknowledged only after the
event and its steps are durable; steps run in order, gate on their predecessors, retry with
jittered backoff, dead-letter after five attempts, and park a timed-out call for
reconciliation instead of duplicating a CRM write. Rate limits are a Postgres token bucket
spent before anything is written.

**Measured:** 22 tests against real PostgreSQL, and a green end-to-end run in a hosted
notebook where n8n received the webhook (200), called the engine, and produced one
SUCCEEDED run with exactly one deal (`docs/n8n-run-output.txt`).

**The line to say:** "at-least-once delivery plus an idempotency key is the only honest
design, and the database enforces it."

## 3. Inbox to action
`inbox-to-action` (local)

**What it proves:** measurement as the deliverable. A schema with explicit abstention, a
deterministic rule baseline, routing that stores its reason, drafts that may only state
extracted facts, approval with one winner, and an outbox instead of a send.

**Measured:** whole-record accuracy 25.0% [17.0-35.2] on 84 real support messages with
adjudicated intent labels; intent 72.2% precision at 85.7% coverage; urgency 47.9%. The
baseline is deliberately untuned, and its weakness is the argument for the LLM extractor.

**The line to say:** "25% with an interval of 17 to 35 is what the model has to beat, and I
can tell you which field it wins on."

## How they fit together

One thesis, three competencies: **reliability** (1), **integration** (2), **measurement**
(3). None of them is a chatbot demo, and each has a test suite that would fail if the
guarantee it claims were removed.

## What is not done

None of the three is deployed. Each needs a host account and, for a public demo, a public
repo; Project 2 would also need a WhatsApp Business sandbox to show real Meta traffic. The
work is complete and tested up to the deploy, and the deploy is waiting on the owner's
decision rather than on code.
