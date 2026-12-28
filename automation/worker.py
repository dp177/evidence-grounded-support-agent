"""One worker tick: process one queued run, then one dispatch.

Run it in a loop (``python -m automation.worker``) or drive it from tests.
A crashed worker leaves its job RUNNING; ``requeue_stale`` puts it back.
"""
from __future__ import annotations

from . import service
from .db import connect
from .pipeline import StubPipeline


def requeue_stale(conn, older_than_seconds: int = 60) -> int:
    with conn.transaction():
        rows = conn.execute(
            "update jobs set status = 'QUEUED', last_error = coalesce(last_error, 'stale claim') "
            "where status = 'RUNNING' and locked_at < now() - make_interval(secs => %s) "
            "returning id", (older_than_seconds,),
        ).fetchall()
        conn.execute(
            "update dispatches set status = 'PENDING' where status = 'SENDING' "
            "and created_at < now() - make_interval(secs => %s)", (older_than_seconds,),
        )
    return len(rows)


def tick(conn, pipeline=None) -> dict:
    pipeline = pipeline or StubPipeline()
    out = {"processed": None, "dispatched": None}
    job = service.claim_job(conn)
    if job and job["kind"] == "process_run":
        out["processed"] = service.process_run(conn, job["payload"]["run_id"], pipeline)
        service.finish_job(conn, job["id"])
    elif job:
        service.finish_job(conn, job["id"])

    dispatch = service.claim_dispatch(conn)
    if dispatch is not None:
        out["dispatched"] = service.send_dispatch(conn, dispatch, service.TableSink(conn))
    return out


if __name__ == "__main__":  # pragma: no cover
    import time
    while True:
        with connect() as conn:
            requeue_stale(conn)
            tick(conn)
        time.sleep(1)
