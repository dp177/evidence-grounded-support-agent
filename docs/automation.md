# Approval-queue automation layer (Project 1)

The existing pipeline answers one message at a time in memory. This layer is what turns
it into automation: a durable queue, a review queue a human actually works from, and a
dispatch path that cannot send the same thing twice. It sits beside `src/support_agent/`
and does not modify it.

Design review that set the scope: [`design-review.md`](design-review.md). Decisions and
their reasons: [`../DECISIONS.md`](../DECISIONS.md) (D1-D9).

## Run it

```bash
pip install -r requirements-automation.txt
python3 -m pytest tests_automation -q      # 9 tests, real PostgreSQL 16, no server install
python3 scripts/demo_automation.py         # end-to-end run, prints the audit trail
```

Tests and the demo start an embedded PostgreSQL (`pgserver`) and use a throwaway data
directory. Point `AUTOMATION_DSN` at a normal PostgreSQL instance to run against one.

## State machines

```
run:       QUEUED -> PROCESSING -> REVIEW_REQUIRED | AUTO_APPROVED | BLOCKED | FAILED
           FAILED -> QUEUED (retry)

case:      PENDING -> APPROVED | REJECTED          (one decision wins)
           PENDING -> EDIT -> PENDING (new immutable proposal version)

dispatch:  PENDING -> SENDING -> SENT | FAILED -> PENDING (requeue)
```

Gate outcomes are `PASS`, `REVIEW_REQUIRED` and `HARD_BLOCK`. A hard block is not a
review state: `decide()` refuses it, so no Approve button can authorise a possible
disclosure of another customer's data (decision D2).

## What the tests prove

| Test | What it proves |
| --- | --- |
| duplicate delivery | The same provider message twice creates one inbound row, one run, one job |
| clean run | PASS on every gate auto-approves, enqueues one dispatch, one sink message |
| replay of a run | Reprocessing the same run writes no second proposal and no second case |
| hard block | A blocked case raises on approve and enqueues no dispatch |
| uncertain intent | The case waits in PENDING and only a human decision moves it |
| edit | An edit writes proposal v2, keeps v1 immutable, and the dispatch key follows v2 |
| 8 concurrent approvals | Exactly one winner, one decision row, one dispatch (conditional UPDATE) |
| crash between send and record | Requeueing re-sends with the same idempotency key; the sink still has one row |
| audit log | Append-only at the database level, contiguously sequenced per aggregate |

## What is not built yet

- **The adapter is an extractive baseline, not the LLM pipeline.** `automation/pipeline_real.py`
  classifies with TF-IDF + logistic regression on the 175 adjudicated golden messages and
  drafts the closest historical resolution from 100 real cases. The LLM generator in
  `src/support_agent/generation` still needs torch and sentence-transformers before it can
  be wired behind the same interface.
- **Real numbers, with their caveat.** `docs/real-pipeline-numbers.txt` is the output of
  `scripts/eval_real_pipeline.py`: 61.1% 14-way intent accuracy [53.8-68.1] out of fold, and
  at the 0.22 gate threshold 33.1% of messages auto-answer at 93.1% accuracy [83.6-97.3].
  The 81.1% auto-pass figure further down that file is in-sample, because the shipped model
  is trained on all 175 messages; the out-of-fold table is the honest one.
- **Eval scoring exists but only on stub data.** `python3 -m automation.evaluation` scores
  every recorded run (auto-approve, review, block, gate pass, edit, dispatch rates, each
  with a 95% Wilson interval) and stores the result in `eval_runs`. Until the real pipeline
  adapter exists, the numbers describe the stub, not the support agent.
- **No auth, no webhook signature verification, no rate limiting.** `/ingest` is open on
  localhost; a real deployment needs an HMAC check and per-sender limits.
- **No UI.** The queue is JSON over HTTP; a review page comes after the numbers exist.
- **No dispatch channel.** `TableSink` writes to a table on purpose (decision D3).
