"""HTTP surface: ingest, the review queue, and dispatch draining."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager, contextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import service
from .db import apply_schema, connect
from .pipeline import StubPipeline


@asynccontextmanager
async def lifespan(_: FastAPI):
    # The deployed instance owns its schema: every table is created on boot with
    # "if not exists", so a fresh database needs no manual migration step and a
    # restart is a no-op. Locally the tests call apply_schema themselves.
    with connect() as conn:
        apply_schema(conn)
    yield


app = FastAPI(title="Support approval automation", lifespan=lifespan)

_pipeline = StubPipeline()


@contextmanager
def db():
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


class IngestRequest(BaseModel):
    source: str = Field(examples=["webhook", "email", "whatsapp"])
    external_id: str
    customer_ref: str
    body: str


class DecisionRequest(BaseModel):
    reviewer: str
    action: str = Field(pattern="^(?i)(approve|edit|reject)$")
    edited_reply: str | None = None


@app.get("/health")
def health():
    """Readiness: the process is up and the database answers."""
    with db() as conn:
        conn.execute("select 1").fetchone()
    return {"status": "ok"}


@app.post("/ingest", status_code=202)
def ingest(req: IngestRequest):
    with db() as conn:
        out = service.ingest(conn, req.source, req.external_id, req.customer_ref, req.body)
    if out["duplicate"]:
        return {"duplicate": True, **out}
    # Process the run we just created, in the request, so the demo and the tests
    # do not need a background loop. The worker path is identical.
    with db() as conn:
        service.process_run(conn, out["run_id"], _pipeline)
        conn.execute("update jobs set status = 'DONE' where kind = 'process_run' "
                     "and payload->>'run_id' = %s", (out["run_id"],))
        conn.commit()
    with db() as conn:
        run = conn.execute("select status from processing_runs where id = %s",
                           (out["run_id"],)).fetchone()
        case = conn.execute("select id, status from review_cases where run_id = %s",
                            (out["run_id"],)).fetchone()
    return {"duplicate": False, "run_id": out["run_id"], "run_status": run["status"],
            "case_id": str(case["id"]) if case else None,
            "case_status": case["status"] if case else None}


@app.get("/review/cases")
def list_cases(status: str = "PENDING"):
    with db() as conn:
        rows = conn.execute(
            "select c.id, c.status, c.current_proposal_version, c.block_reason, "
            "       r.id as run_id, m.body, p.reply_text, p.intent "
            "from review_cases c join processing_runs r on r.id = c.run_id "
            "join inbound_messages m on m.id = r.message_id "
            "join proposals p on p.run_id = r.id and p.version = c.current_proposal_version "
            "where c.status = %s order by c.created_at",
            (status,),
        ).fetchall()
    return {"count": len(rows), "cases": [dict(r) | {"id": str(r["id"]), "run_id": str(r["run_id"])}
                                          for r in rows]}


@app.post("/review/cases/{case_id}/decision")
def decide(case_id: str, req: DecisionRequest):
    with db() as conn:
        try:
            return service.decide(conn, case_id, req.reviewer, req.action, req.edited_reply)
        except service.NotFound:
            raise HTTPException(404, "case not found")
        except service.HardBlocked as exc:
            raise HTTPException(409, f"hard block cannot be decided in the queue: {exc}")
        except service.Conflict as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))


@app.post("/dispatch/drain")
def drain(limit: int = 10):
    sent = []
    with db() as conn:
        sink = service.TableSink(conn)
        for _ in range(limit):
            dispatch = service.claim_dispatch(conn)
            if dispatch is None:
                break
            sent.append(service.send_dispatch(conn, dispatch, sink))
    return {"sent": len(sent), "dispatches": sent}
