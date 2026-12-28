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

