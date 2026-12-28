"""The state machine: ingest, process, review, dispatch, audit.

Every state change and its audit event commit in the same transaction. The only
work done outside a transaction is the pipeline call itself, so a crash between
the pipeline call and the write leaves the run PROCESSING with no proposal and
the retry path re-derives it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb

from .pipeline import GateOutcome, Pipeline


class Conflict(Exception):
    """The action lost a race, or the case is not in a state that allows it."""


class HardBlocked(Exception):
    """A HARD_BLOCK case cannot be approved or edited through the review queue."""


class NotFound(Exception):
    pass


def audit(conn, aggregate_type: str, aggregate_id, event_type: str,
          actor_type: str, actor_id: str, payload: dict) -> None:
    """Append an audit event with the next sequence number for its aggregate.

    The caller holds the aggregate's row lock (every call site updates or locks
    the aggregate first), so the read-then-insert below cannot interleave.
    """
    seq = conn.execute(
        "select coalesce(max(seq), 0) + 1 as s from audit_events "
        "where aggregate_type = %s and aggregate_id = %s",
        (aggregate_type, aggregate_id),
    ).fetchone()["s"]
    conn.execute(
        "insert into audit_events (aggregate_type, aggregate_id, seq, event_type, "
        "actor_type, actor_id, payload) values (%s,%s,%s,%s,%s,%s,%s)",
        (aggregate_type, aggregate_id, seq, event_type, actor_type, actor_id, Jsonb(payload)),
    )


def ingest(conn, source: str, external_id: str, customer_ref: str, body: str) -> dict:
    """Persist an inbound message once and enqueue exactly one run for it."""
    with conn.transaction():
        row = conn.execute(
            "insert into inbound_messages (source, external_id, customer_ref, body) "
            "values (%s,%s,%s,%s) on conflict (source, external_id) do nothing returning id",
            (source, external_id, customer_ref, body),
        ).fetchone()
        if row is None:
            existing = conn.execute(
                "select id from inbound_messages where source = %s and external_id = %s",
                (source, external_id),
            ).fetchone()
            run = conn.execute(
                "select id, status from processing_runs where message_id = %s", (existing["id"],)
            ).fetchone()
            return {"duplicate": True, "message_id": str(existing["id"]),
                    "run_id": str(run["id"]), "run_status": run["status"]}

        run = conn.execute(
            "insert into processing_runs (message_id) values (%s) returning id, status",
            (row["id"],),
        ).fetchone()
        conn.execute(
            "insert into jobs (kind, payload) values ('process_run', %s)",
            (Jsonb({"run_id": str(run["id"])}),),
        )
        audit(conn, "run", run["id"], "RUN_QUEUED", "system", "ingest",
              {"message_id": str(row["id"]), "source": source})
        return {"duplicate": False, "message_id": str(row["id"]),
                "run_id": str(run["id"]), "run_status": run["status"]}


def claim_job(conn):
    """Claim one due job without blocking other workers."""
    with conn.transaction():
        return conn.execute(
            "update jobs set status = 'RUNNING', attempts = attempts + 1, locked_at = now() "
            "where id = (select id from jobs where status = 'QUEUED' and run_after <= now() "
            "            order by id for update skip locked limit 1) "
            "returning id, kind, payload, attempts"
        ).fetchone()


def finish_job(conn, job_id: int, status: str = "DONE", error: str | None = None) -> None:
    with conn.transaction():
        conn.execute("update jobs set status = %s, last_error = %s where id = %s",
                     (status, error, job_id))


def process_run(conn, run_id, pipeline: Pipeline) -> dict | None:
    """Run the pipeline for a claimed run and record the outcome once."""
    with conn.transaction():
        run = conn.execute(
            "update processing_runs set status = 'PROCESSING', attempts = attempts + 1, "
            "updated_at = now() where id = %s and status in ('QUEUED','FAILED') "
            "returning id, message_id",
            (run_id,),
        ).fetchone()
        if run is None:
            return None  # already processed or not claimable; the retry is a no-op
        message = conn.execute("select body, customer_ref from inbound_messages where id = %s",
                               (run["message_id"],)).fetchone()
        audit(conn, "run", run["id"], "RUN_PROCESSING", "system", "worker", {})

    result = pipeline.run(message["body"], message["customer_ref"])

    with conn.transaction():
        version = 1
        conn.execute(
            "insert into proposals (run_id, version, reply_text, intent, evidence, created_by) "
            "values (%s,%s,%s,%s,%s,'pipeline')",
            (run_id, version, result.reply_text, result.intent, Jsonb(result.evidence)),
        )
        for gate in result.gates:
            conn.execute(
                "insert into gate_results (run_id, proposal_version, gate, outcome, detail) "
                "values (%s,%s,%s,%s,%s) on conflict (run_id, proposal_version, gate) do nothing",
                (run_id, version, gate.gate, gate.outcome.value, gate.detail),
            )
        outcomes = {g.outcome for g in result.gates}
        if GateOutcome.HARD_BLOCK in outcomes:
            run_status, case_status = "BLOCKED", "BLOCKED"
            reason = next(g.detail for g in result.gates if g.outcome is GateOutcome.HARD_BLOCK)
        elif GateOutcome.REVIEW_REQUIRED in outcomes:
            run_status, case_status, reason = "REVIEW_REQUIRED", "PENDING", None
        else:
            run_status, case_status, reason = "AUTO_APPROVED", "APPROVED", None

        conn.execute("update processing_runs set status = %s, updated_at = now() where id = %s",
                     (run_status, run_id))
        case = conn.execute(
            "insert into review_cases (run_id, status, current_proposal_version, block_reason, "
            "decided_by, decided_at) values (%s,%s,%s,%s,%s, "
            "case when %s = 'APPROVED' then now() else null end) returning id",
            (run_id, case_status, version, reason,
             "policy" if case_status == "APPROVED" else None, case_status),
        ).fetchone()
        audit(conn, "run", run_id, f"RUN_{run_status}", "system", "worker",
              {"case_id": str(case["id"]), "gates": [g.outcome.value for g in result.gates]})
        audit(conn, "case", case["id"], "CASE_CREATED", "system", "worker",
              {"status": case_status, "proposal_version": version, "reason": reason})

        if case_status == "APPROVED":
            _enqueue_dispatch(conn, case["id"], version, actor=("system", "policy"))
        return {"run_id": str(run_id), "status": run_status, "case_id": str(case["id"])}


def _enqueue_dispatch(conn, case_id, version: int, actor: tuple[str, str]) -> None:
    key = f"{case_id}:{version}"
    row = conn.execute(
        "insert into dispatches (case_id, proposal_version, idempotency_key) "
        "values (%s,%s,%s) on conflict (idempotency_key) do nothing returning id",
        (case_id, version, key),
    ).fetchone()
    if row is None:
        return
    conn.execute("insert into jobs (kind, payload) values ('dispatch', %s)",
                 (Jsonb({"dispatch_id": str(row["id"])}),))
    audit(conn, "case", case_id, "DISPATCH_ENQUEUED", actor[0], actor[1],
          {"dispatch_id": str(row["id"]), "idempotency_key": key})


def decide(conn, case_id, reviewer: str, action: str, edited_reply: str | None = None) -> dict:
    """Record one reviewer decision. Only one decision wins a race."""
    action = action.upper()
    if action not in {"APPROVE", "EDIT", "REJECT"}:
        raise ValueError(f"unknown action {action}")

    with conn.transaction():
        case = conn.execute("select * from review_cases where id = %s", (case_id,)).fetchone()
        if case is None:
            raise NotFound(str(case_id))
        if case["status"] == "BLOCKED":
            raise HardBlocked(case["block_reason"] or "hard block")
        version = case["current_proposal_version"]

        if action == "EDIT":
            if not edited_reply:
                raise ValueError("EDIT requires edited_reply")
            if case["status"] != "PENDING":
                raise Conflict(f"case is {case['status']}")
            updated = conn.execute(
                "update review_cases set current_proposal_version = %s "
                "where id = %s and status = 'PENDING' and current_proposal_version = %s "
                "returning id",
                (version + 1, case_id, version),
            ).fetchone()
            if updated is None:
                raise Conflict("case changed while editing")
            conn.execute(
                "insert into proposals (run_id, version, reply_text, intent, evidence, created_by) "
                "select run_id, %s, %s, intent, evidence, %s from proposals "
                "where run_id = %s and version = %s",
                (version + 1, edited_reply, f"reviewer:{reviewer}", case["run_id"], version),
            )
            conn.execute(
                "insert into review_decisions (case_id, reviewer, action, proposal_version, edited_reply) "
                "values (%s,%s,'EDIT',%s,%s)",
                (case_id, reviewer, version, edited_reply),
            )
            audit(conn, "case", case_id, "CASE_EDITED", "human", reviewer,
                  {"previous_version": version, "new_version": version + 1})
            return {"case_id": str(case_id), "status": "PENDING",
                    "proposal_version": version + 1, "applied": True}

        new_status = "APPROVED" if action == "APPROVE" else "REJECTED"
        updated = conn.execute(
            "update review_cases set status = %s, decided_by = %s, decided_at = now() "
            "where id = %s and status = 'PENDING' and current_proposal_version = %s "
            "returning id",
            (new_status, reviewer, case_id, version),
        ).fetchone()
        if updated is None:
            replay = conn.execute(
                "select 1 from review_decisions where case_id = %s and reviewer = %s "
                "and action = %s and proposal_version = %s",
                (case_id, reviewer, action, version),
            ).fetchone()
            if replay:
                return {"case_id": str(case_id), "status": case["status"],
                        "proposal_version": version, "applied": False, "replayed": True}
            raise Conflict(f"case is {case['status']}")

        conn.execute(
            "insert into review_decisions (case_id, reviewer, action, proposal_version) "
            "values (%s,%s,%s,%s)",
            (case_id, reviewer, action, version),
        )
        audit(conn, "case", case_id, f"CASE_{new_status}", "human", reviewer,
              {"previous_status": "PENDING", "proposal_version": version})
        if new_status == "APPROVED":
            _enqueue_dispatch(conn, case_id, version, actor=("human", reviewer))
        return {"case_id": str(case_id), "status": new_status,
                "proposal_version": version, "applied": True}


def claim_dispatch(conn):
    with conn.transaction():
        return conn.execute(
            "update dispatches set status = 'SENDING', attempts = attempts + 1 "
            "where id = (select id from dispatches where status in ('PENDING','FAILED') "
            "            order by id for update skip locked limit 1) "
            "returning id, case_id, proposal_version, idempotency_key, attempts"
        ).fetchone()


def send_dispatch(conn, dispatch, sink) -> dict:
    """Send once per idempotency key, then record the result."""
    payload = conn.execute(
        "select p.reply_text, p.intent, p.evidence, m.customer_ref "
        "from review_cases c "
        "join processing_runs r on r.id = c.run_id "
        "join inbound_messages m on m.id = r.message_id "
        "join proposals p on p.run_id = r.id and p.version = %s "
        "where c.id = %s",
        (dispatch["proposal_version"], dispatch["case_id"]),
    ).fetchone()
    body = {"to": payload["customer_ref"], "text": payload["reply_text"],
            "intent": payload["intent"], "evidence": payload["evidence"],
            "idempotency_key": dispatch["idempotency_key"]}
    ref = sink.send(dispatch["idempotency_key"], str(dispatch["case_id"]), body)
    with conn.transaction():
        conn.execute("update dispatches set status = 'SENT', sent_at = now(), sink_ref = %s "
                     "where id = %s", (ref, dispatch["id"]))
        audit(conn, "case", dispatch["case_id"], "DISPATCH_SENT", "system", "worker",
              {"dispatch_id": str(dispatch["id"]), "sink_ref": ref,
               "idempotency_key": dispatch["idempotency_key"]})
    return {"dispatch_id": str(dispatch["id"]), "sink_ref": ref}


class TableSink:
    """Local sink standing in for a real outbound channel (decision D3)."""

    def __init__(self, conn):
        self.conn = conn

    def send(self, idempotency_key: str, case_id: str, payload: dict) -> str:
        with self.conn.transaction():
            row = self.conn.execute(
                "insert into sink_messages (idempotency_key, case_id, payload) "
                "values (%s,%s,%s) on conflict (idempotency_key) do nothing "
                "returning idempotency_key",
                (idempotency_key, case_id, Jsonb(payload)),
            ).fetchone()
        return idempotency_key if row else f"dup:{idempotency_key}"
