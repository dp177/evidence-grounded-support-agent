import math

from automation import evaluation, service
from automation.pipeline import StubPipeline


def seed(conn):
    """One auto-approved run, one reviewed and approved, one hard blocked."""
    p = StubPipeline()
    for ext, body, ref in [
        ("e1", "my parcel is late", "cust-1"),
        ("e2", "hello, something odd", "cust-2"),
        ("e3", "check the order for cust-999", "cust-3"),
    ]:
        out = service.ingest(conn, "webhook", ext, ref, body)
        service.process_run(conn, out["run_id"], p)
    case = conn.execute("select id from review_cases where status = 'PENDING'").fetchone()
    service.decide(conn, case["id"], "reviewer-1", "APPROVE")


def test_wilson_interval_matches_known_values():
    lo, hi = evaluation.wilson(50, 100)
    assert 0.40 < lo < 0.41 and 0.59 < hi < 0.60
    assert evaluation.wilson(0, 0) == (0.0, 0.0)
    lo, hi = evaluation.wilson(0, 10)
    assert lo == 0.0 and 0.25 < hi < 0.31


def test_metrics_reflect_the_recorded_state(conn):
    seed(conn)
    metrics = evaluation.collect(conn)
    assert metrics["runs_scored"] == 3
    assert metrics["run_outcomes"] == {"AUTO_APPROVED": 1, "REVIEW_REQUIRED": 1, "BLOCKED": 1}
    assert metrics["auto_approved"]["successes"] == 1
    assert metrics["auto_approved"]["n"] == 3
    assert math.isclose(metrics["auto_approved"]["rate"], 1 / 3, rel_tol=1e-3)
    assert metrics["blocked"]["successes"] == 1
    assert metrics["human_decisions"] == 1
    assert metrics["edit_rate"]["rate"] == 0.0
    assert metrics["gate_pass"]["n"] > 0
    assert metrics["median_decision_seconds"] is not None


def test_edit_rate_counts_edits_against_decisions(conn):
    out = service.ingest(conn, "webhook", "x1", "cust-1", "hello, something odd")
    service.process_run(conn, out["run_id"], StubPipeline())
    case = conn.execute("select id from review_cases").fetchone()
    service.decide(conn, case["id"], "reviewer-1", "EDIT", "Corrected reply.")
    service.decide(conn, case["id"], "reviewer-2", "APPROVE")
    metrics = evaluation.collect(conn)
    assert metrics["edit_rate"]["successes"] == 1
    assert metrics["edit_rate"]["n"] == 2


def test_record_persists_a_traceable_eval_run(conn):
    seed(conn)
    result = evaluation.record(conn)
    row = conn.execute("select * from eval_runs where id = %s", (result["eval_run_id"],)).fetchone()
    assert row["runs_scored"] == 3
    assert row["metrics"]["auto_approved"]["n"] == 3
    report = evaluation.format_report(result)
    assert "runs scored: 3" in report and "n=" in report
