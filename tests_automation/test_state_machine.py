import threading

import pytest

from automation import service
from automation.pipeline import StubPipeline


def ingest(conn, ext="m1", body="my parcel is late", ref="cust-1"):
    return service.ingest(conn, "webhook", ext, ref, body)


def test_duplicate_delivery_creates_one_run_and_one_job(conn):
    first = ingest(conn)
    second = ingest(conn)
    assert first["duplicate"] is False
    assert second["duplicate"] is True
    assert first["run_id"] == second["run_id"]
    assert conn.execute("select count(*) as n from processing_runs").fetchone()["n"] == 1
    assert conn.execute("select count(*) as n from jobs").fetchone()["n"] == 1


def test_clean_run_auto_approves_and_dispatches_once(conn):
    out = ingest(conn)
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select * from review_cases").fetchone()
    assert case["status"] == "APPROVED"
    dispatch = conn.execute("select * from dispatches").fetchone()
    assert dispatch["status"] == "PENDING"
    service.send_dispatch(conn, service.claim_dispatch(conn), service.TableSink(conn))
    assert conn.execute("select count(*) as n from sink_messages").fetchone()["n"] == 1
    events = [r["event_type"] for r in conn.execute(
        "select event_type from audit_events order by id").fetchall()]
    assert events[:3] == ["RUN_QUEUED", "RUN_PROCESSING", "RUN_AUTO_APPROVED"]
    assert "DISPATCH_SENT" in events


def test_replay_of_the_same_run_produces_no_second_proposal(conn):
    out = ingest(conn)
    first = service.process_run(conn, out["run_id"], StubPipeline())
    again = service.process_run(conn, out["run_id"], StubPipeline())
    assert first is not None and again is None
    assert conn.execute("select count(*) as n from proposals").fetchone()["n"] == 1
    assert conn.execute("select count(*) as n from review_cases").fetchone()["n"] == 1


def test_hard_block_cannot_be_approved_through_the_queue(conn):
    out = ingest(conn, ext="m2", body="please check order for cust-999", ref="cust-1")
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select * from review_cases").fetchone()
    assert case["status"] == "BLOCKED"
    with pytest.raises(service.HardBlocked):
        service.decide(conn, case["id"], "reviewer-1", "APPROVE")
    assert conn.execute("select count(*) as n from dispatches").fetchone()["n"] == 0


def test_uncertain_intent_waits_for_a_human(conn):
    out = ingest(conn, ext="m3", body="hello, something odd happened")
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select * from review_cases").fetchone()
    assert case["status"] == "PENDING"
    result = service.decide(conn, case["id"], "reviewer-1", "APPROVE")
    assert result["applied"] is True
    assert conn.execute("select count(*) as n from dispatches").fetchone()["n"] == 1


def test_edit_creates_a_new_immutable_version(conn):
    out = ingest(conn, ext="m4", body="hello, something odd happened")
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select * from review_cases").fetchone()
    edited = service.decide(conn, case["id"], "reviewer-1", "EDIT", "A corrected reply.")
    assert edited["proposal_version"] == 2
    row = conn.execute("select * from review_cases where id = %s", (case["id"],)).fetchone()
    assert row["status"] == "PENDING" and row["current_proposal_version"] == 2
    versions = [r["version"] for r in conn.execute(
        "select version from proposals order by version").fetchall()]
    assert versions == [1, 2]
    approved = service.decide(conn, case["id"], "reviewer-2", "APPROVE")
    assert approved["status"] == "APPROVED"
    dispatch = conn.execute("select * from dispatches").fetchone()
    assert dispatch["idempotency_key"] == f"{case['id']}:2"


def test_concurrent_approvals_have_exactly_one_winner(conn, dsn):
    out = ingest(conn, ext="m5", body="hello, something odd happened")
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select * from review_cases").fetchone()

    results, errors = [], []
    barrier = threading.Barrier(8)

    def worker(i):
        from automation.db import connect
        c = connect(dsn)
        try:
            barrier.wait()
            results.append(service.decide(c, case["id"], f"reviewer-{i}", "APPROVE"))
        except service.Conflict as exc:
            errors.append(str(exc))
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]

    assert len(results) == 1, results
    assert len(errors) == 7
    assert conn.execute("select count(*) as n from review_decisions").fetchone()["n"] == 1
    assert conn.execute("select count(*) as n from dispatches").fetchone()["n"] == 1


def test_dispatch_retry_after_crash_does_not_double_send(conn, dsn):
    out = ingest(conn, ext="m6", body="hello, something odd happened")
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select * from review_cases").fetchone()
    service.decide(conn, case["id"], "reviewer-1", "APPROVE")

    dispatch = service.claim_dispatch(conn)
    sink = service.TableSink(conn)
    sink.send(dispatch["idempotency_key"], str(dispatch["case_id"]), {"text": "first"})
    # worker dies before recording SENT; a stale requeue sends it again
    conn.execute("update dispatches set status = 'PENDING' where id = %s", (dispatch["id"],))
    conn.commit()
    again = service.claim_dispatch(conn)
    assert again["id"] == dispatch["id"]
    service.send_dispatch(conn, again, sink)
    assert conn.execute("select count(*) as n from sink_messages").fetchone()["n"] == 1
    assert conn.execute("select status from dispatches").fetchone()["status"] == "SENT"


def test_audit_log_is_append_only_and_sequenced(conn):
    out = ingest(conn, ext="m7")
    service.process_run(conn, out["run_id"], StubPipeline())
    rows = conn.execute(
        "select seq, event_type from audit_events where aggregate_type = 'run' "
        "and aggregate_id = %s order by seq", (out["run_id"],)).fetchall()
    assert [r["seq"] for r in rows] == list(range(1, len(rows) + 1))
    with pytest.raises(Exception):
        conn.execute("update audit_events set event_type = 'TAMPERED' where id = 1")
    conn.rollback()


def test_health_reports_the_database(dsn):
    import os
    os.environ["AUTOMATION_DSN"] = dsn
    from fastapi.testclient import TestClient
    from automation.api import app
    client = TestClient(app)
    assert client.get("/health").json() == {"status": "ok"}


def test_root_serves_a_landing_page(dsn):
    """The deployed root is what a reader opens first: it must render as HTML."""
    import os
    os.environ["AUTOMATION_DSN"] = dsn
    from fastapi.testclient import TestClient
    from automation.api import app
    r = TestClient(app).get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "Approval-queue support agent" in r.text
    assert "61.1%" in r.text
