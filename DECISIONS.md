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

