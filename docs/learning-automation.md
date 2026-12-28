# Learning: what the automation layer does, and why not the obvious alternative

Written so the project can be defended line by line in an interview. Every entry is a
technique that is actually in `automation/`, what it buys, and the alternative that was
rejected. If you cannot explain an entry out loud in one minute, read it again.

## 1. Postgres constraints instead of application checks

**Used for:** one message per provider event id (`unique (source, external_id)`), one
run per message (`unique` on `processing_runs.message_id`), one dispatch per case
version (`dispatches.idempotency_key` unique), one deal per external key.

**Why:** an application check is a race. Two workers can both `SELECT` "no row exists"
before either `INSERT`s. A unique index is decided by the database under a lock, so the
second writer gets a conflict no matter the timing. Every "cannot happen twice" claim in
the README is a constraint, not a `if`.

**Why not:** `SELECT` then `INSERT` (racy), or a Redis lock (another moving part, and it
expires). **Interview question:** "what if two instances process the same message?" The
answer is that the second `INSERT` fails and the code treats the conflict as a duplicate.

## 2. Conditional UPDATE instead of a lock for review decisions

**Used for:** `UPDATE review_cases SET status='APPROVED' WHERE id=%s AND status='PENDING'
AND current_proposal_version=%s`. Zero rows means someone else won.

**Why:** it is one statement, so the winner is decided by the row lock the UPDATE takes
anyway. No advisory locks, no lock ordering, no "forgot to unlock on the error path".
The loser gets a clean 409 instead of a stale decision applied twice.

**Why not:** `SELECT ... FOR UPDATE` then `UPDATE` (two round trips, and the check is
separated from the write), or an optimistic version column the client has to send
(puts correctness in the client). **Interview question:** "what does the losing reviewer
see?" A 409, and their decision is not recorded - which is the honest outcome.

## 3. At-least-once delivery plus idempotency, not exactly-once

**Used for:** webhook ingest, dispatch to the sink, CRM writes.

**Why:** exactly-once across a network boundary does not exist. Any component can die
after the work and before the acknowledgement, so the sender must retry, so the receiver
must be able to absorb the retry. The design is: duplicates are allowed to arrive, and a
unique key makes the second one a no-op.

**Why not:** claiming exactly-once, or deduplicating in memory (lost on restart).
**Interview question:** "how do you avoid sending the same reply twice?" The dispatch
key is `case_id:proposal_version`; the second attempt hits the unique index.

## 4. Claiming work with FOR UPDATE SKIP LOCKED, not a queue service

**Used for:** the run job queue, the dispatch queue, and the workflow steps in Project 2.

**Why:** Postgres already holds the work item and the state change in one transaction.
`SKIP LOCKED` lets several workers claim different rows without blocking each other, and
a crashed worker's row is visible as `RUNNING` with a stale `locked_at`, which
`requeue_stale()` puts back. No broker to run, no dual-write between broker and database.

**Why not:** Redis or SQS (two systems to keep consistent, and the "did the job run
before the crash?" question comes back). **Interview question:** "what happens if the
worker dies mid-job?" The row stays `RUNNING`; the stale sweep requeues it; the pipeline
call is idempotent by run id, so the retry writes nothing new.

## 5. Transactional outbox, not "send inside the request"

**Used for:** every dispatch, and the workflow's CRM writes.

**Why:** a request that sends and then fails to record the send will send again. Writing
the intent to send in the same transaction as the state change makes the send a
consequence of committed state, so a crash cannot create an unrecorded send or a
recorded send that never happened.

**Why not:** calling the provider inside the transaction (slow transaction, and the
provider's success is not part of your commit). **Interview question:** "what if the
provider times out?" That is the reconciliation path, not a blind retry.

## 6. Three gate outcomes, not pass/fail

**Used for:** `PASS`, `REVIEW_REQUIRED`, `HARD_BLOCK`.

**Why:** an Approve button must not be able to authorise everything. An uncertain intent
is a fair review item; a possible disclosure of another customer's reference is not
something a reviewer should be able to click through. Collapsing the two into "needs
review" hands the most dangerous cases to the least supervised path.

**Why not:** a single boolean, or a numeric risk score with a threshold (harder to
explain, and the threshold hides the distinction). **Interview question:** "can a human
override anything?" No - `decide()` refuses a `BLOCKED` case, and that refusal is tested.

## 7. Immutable proposal versions, not editing in place

**Used for:** reviewer edits.

**Why:** the audit has to answer "what exactly was approved". If an edit mutates the
proposal, the approved text and the text the model produced become the same row, and the
diff is gone. An edit writes version N+1 and the case points at it; version N stays.

**Why not:** a `replies` table with an `updated_at` (loses history), or a JSON patch log
(reconstructing the text is now your problem). **Interview question:** "how do you know
what the model said versus what the human sent?" Two rows.

## 8. Append-only audit with a per-aggregate sequence

**Used for:** every state change.

**Why:** a log you can edit is not evidence. The trigger rejects UPDATE and DELETE; the
sequence per aggregate makes gaps visible, so a missing event is detectable rather than
silent. Events are written in the same transaction as the change they describe.

**Why not:** application-level "don't update this table" (one bad migration breaks it),
or a message log in a broker (retention expires). **Interview question:** "how do you
prove nothing was tampered with?" You do not claim cryptography - you claim a database
permission boundary and a detectable gap. Saying more than that would be a lie.

## 9. Wilson intervals, not a bare accuracy number

**Used for:** every reported metric.

**Why:** 61% on 175 examples is not 61% on the population; the interval is 53.8-68.1. The
interval is also a communication tool: it stops a weak result from being quoted as a
strong one, and it makes sample size a visible decision rather than an accident.

**Why not:** a normal approximation (breaks at small n and near 0/1), or a bootstrap
(fine, but unnecessary for a proportion and harder to read in a code review).
**Interview question:** "how confident are you in 61%?" 95% confident it is between 53.8
and 68.1, on this sample, with this mapping of labels to classes.

## 10. A threshold chosen from a measured curve, not a feeling

**Used for:** the intent gate at 0.22.

**Why:** the threshold is the most consequential number in the system, so it was read off
an out-of-fold coverage/precision curve: 0.22 auto-answers 33.1% of messages at 93.1%
accuracy, while 0.18 answers half at 86.2%. A wrong auto-answer costs more than a review,
so the curve picks the point.

**Why not:** 0.5 (means "the model's top class is more likely than all others combined",
which has nothing to do with the cost of being wrong), or tuning until the demo looks
good. **Interview question:** "why not auto-answer more?" Because each additional
auto-answer below that point buys coverage with a wrong reply to a real customer.

## 11. In-sample versus out-of-fold, stated out loud

**Used for:** the numbers file.

**Why:** the shipped model is trained on all 175 messages, so its confidence on those
same messages is optimistic. The out-of-fold table is the honest one and the docs say
which is which. An interviewer who spots an in-sample number presented as a result
concludes the author does not understand evaluation; saying it first closes that door.

## 12. Jittered exponential backoff, not fixed retries

**Used for:** workflow steps.

**Why:** fixed retries from many workers synchronise into a thundering herd against the
same failing dependency. Exponential growth plus full jitter spreads the retries while
keeping the order of magnitude. Five attempts, 60s cap, then dead-letter - a step that
failed five times is not going to succeed on the sixth without a human.

**Why not:** infinite retries (the queue fills with poison), or immediate retries (the
dependency is still down).

## The one-line version to say out loud

"The AI part was already there. What I built is the part that makes it safe to run: every
state change is a database transaction, every duplicate is absorbed by a key rather than a
check, every dangerous case cannot be approved away, and every number in the README comes
from a command in the repo with its interval attached."
