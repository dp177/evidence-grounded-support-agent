"""HTTP surface: ingest, the review queue, and dispatch draining."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager, contextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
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


HOME = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Approval-queue support agent</title>
<style>
  body { font: 16px/1.55 -apple-system, Segoe UI, Roboto, sans-serif; margin: 0; background: #fbfbfa; color: #1d1d1b; }
  main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.25rem 4rem; }
  h1 { font-size: 1.9rem; margin: 0 0 .35rem; letter-spacing: -0.01em; }
  .sub { color: #6b6b66; margin: 0 0 2rem; font-size: .95rem; }
  h2 { font-size: .8rem; text-transform: uppercase; letter-spacing: .08em; color: #6b6b66; margin: 2.4rem 0 .7rem; }
  p { margin: 0 0 1rem; }
  .num { border-left: 3px solid #1d1d1b; padding: .2rem 0 .2rem 1rem; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .86rem; }
  pre { background: #f1f0ec; padding: .85rem 1rem; border-radius: 4px; white-space: pre-wrap; word-break: break-word; }
  ul { padding-left: 1.1rem; }
  li { margin-bottom: .5rem; }
  a { color: #1d1d1b; }
  footer { margin-top: 3rem; padding-top: 1rem; border-top: 1px solid #e2e1dc; color: #6b6b66; font-size: .85rem; }
</style>
</head>
<body>
<main>
<h1>Approval-queue support agent</h1>
<p class="sub">Ingest a support message, get a drafted reply, and keep a human in the loop for anything risky.</p>
<p>An inbound support message is ingested, classified and drafted by a grounded pipeline, then held in a review queue. Anything that touches money, and anything the classifier is unsure about, is not answered until a person approves or edits it. Each decision is recorded with the reviewer's name, so the queue is also the audit trail.</p>
<h2>What the numbers say</h2>
<p class="num">On 175 labelled support messages, 14-way intent classification reached <strong>61.1%</strong> out-of-fold accuracy (95% CI 53.8-68.1). A confidence gate auto-answers <strong>33.1%</strong> of messages at <strong>93.1%</strong> precision (95% CI 83.6-97.3); the rest go to a human.</p>
<h2>Try it</h2>
<pre>curl -X POST https://support-approval-queue.onrender.com/ingest \
  -H 'Content-Type: application/json' \
  -d '{"source":"zendesk","external_id":"demo-1","customer_ref":"cust-42",
       "body":"My order 88112 never arrived and I want a refund"}'</pre>
<ul>
  <li><code>POST /ingest</code> returns a run id and a review case.</li>
  <li><code>GET /review/cases</code> lists cases waiting for a decision, with the proposed reply.</li>
  <li><code>POST /review/cases/{case_id}/decision</code> records approve, edit or reject.</li>
  <li><code>GET /health</code> reports readiness, including a query against the database.</li>
</ul>
<h2>Source</h2>
<p><a href="https://github.com/dp177/evidence-grounded-support-agent">github.com/dp177/evidence-grounded-support-agent</a> &mdash; the evaluation behind the numbers is in <code>docs/real-pipeline-numbers.txt</code>, and the requests this page invites are recorded in <code>docs/live-deploy.txt</code>.</p>
<footer>This instance runs on Render's free tier, so it sleeps when idle and the first request can take about 50 seconds. The free Postgres behind it expires on 28 January 2027, after which this demo stops working.</footer>
</main>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index():
    """A human landing page: what this is, what it measured, what to try."""
    return HOME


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
