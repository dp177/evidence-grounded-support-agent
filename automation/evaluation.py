"""Scores every run from the database.

No number in a README may come from anywhere else (decision D9). The harness reads
the recorded state, computes proportions with Wilson intervals, and stores the
result in eval_runs so a claim can be traced to a specific scoring run.

    python3 -m automation.evaluation
"""
from __future__ import annotations

import json
import math

import psycopg
from psycopg.types.json import Jsonb

TERMINAL = ("REVIEW_REQUIRED", "AUTO_APPROVED", "BLOCKED")


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a proportion."""
    if n == 0:
        return (0.0, 0.0)
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - margin), min(1.0, centre + margin))


def _rate(successes: int, n: int) -> dict:
    lo, hi = wilson(successes, n)
    return {"successes": successes, "n": n,
            "rate": round(successes / n, 4) if n else None,
            "ci95": [round(lo, 4), round(hi, 4)]}


def collect(conn: psycopg.Connection) -> dict:
    runs = conn.execute(
        "select status, count(*) as n from processing_runs where status = any(%s) "
        "group by status", (list(TERMINAL),),
    ).fetchall()
    by_status = {r["status"]: r["n"] for r in runs}
    total = sum(by_status.values())

    gates = conn.execute(
        "select outcome, count(*) as n from gate_results group by outcome").fetchall()
    by_gate = {r["outcome"]: r["n"] for r in gates}
    gate_total = sum(by_gate.values())

    decisions = conn.execute(
        "select action, count(*) as n from review_decisions group by action").fetchall()
    by_action = {r["action"]: r["n"] for r in decisions}
    decided = by_action.get("APPROVE", 0) + by_action.get("REJECT", 0)

    dispatch = conn.execute(
        "select status, count(*) as n from dispatches group by status").fetchall()
    by_dispatch = {r["status"]: r["n"] for r in dispatch}
    dispatch_total = sum(by_dispatch.values())

    latency = conn.execute(
        "select percentile_cont(0.5) within group (order by extract(epoch from "
        "(decided_at - created_at))) as p50 from review_cases where decided_at is not null"
    ).fetchone()["p50"]

    return {
        "runs_scored": total,
        "run_outcomes": by_status,
        "auto_approved": _rate(by_status.get("AUTO_APPROVED", 0), total),
        "review_required": _rate(by_status.get("REVIEW_REQUIRED", 0), total),
        "blocked": _rate(by_status.get("BLOCKED", 0), total),
        "gate_pass": _rate(by_gate.get("PASS", 0), gate_total),
        "human_decisions": decided,
        "edit_rate": _rate(by_action.get("EDIT", 0), decided + by_action.get("EDIT", 0)),
        "rejected": by_action.get("REJECT", 0),
        "dispatch_success": _rate(by_dispatch.get("SENT", 0), dispatch_total),
        "median_decision_seconds": round(latency, 3) if latency is not None else None,
    }


def record(conn: psycopg.Connection) -> dict:
    metrics = collect(conn)
    with conn.transaction():
        row = conn.execute(
            "insert into eval_runs (runs_scored, metrics) values (%s, %s) returning id, created_at",
            (metrics["runs_scored"], Jsonb(metrics)),
        ).fetchone()
    return {"eval_run_id": str(row["id"]), "created_at": row["created_at"].isoformat(),
            "metrics": metrics}


def format_report(result: dict) -> str:
    m = result["metrics"]
    lines = [f"eval run {result['eval_run_id']}  ({result['created_at']})",
             f"runs scored: {m['runs_scored']}", ""]
    rows = [
        ("auto-approved", m["auto_approved"]),
        ("review required", m["review_required"]),
        ("hard blocked", m["blocked"]),
        ("gate PASS", m["gate_pass"]),
        ("dispatched", m["dispatch_success"]),
        ("edited by reviewer", m["edit_rate"]),
    ]
    for label, r in rows:
        if r["rate"] is None:
            lines.append(f"  {label:20} n/a (n=0)")
        else:
            lo, hi = r["ci95"]
            lines.append(f"  {label:20} {r['rate']*100:5.1f}%  "
                         f"[{lo*100:.1f}-{hi*100:.1f}]  n={r['n']}")
    if m["median_decision_seconds"] is not None:
        lines.append(f"  {'median decision':20} {m['median_decision_seconds']:.1f}s")
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    from .db import connect
    with connect() as c:
        print(format_report(record(c)))
