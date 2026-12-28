"""End-to-end demo of the approval queue against a real PostgreSQL.

Starts an embedded PostgreSQL, applies the schema, then drives the HTTP surface:
a clean message auto-approves and dispatches, a duplicate delivery is absorbed, an
ambiguous message waits in the queue, and an approved case is dispatched once.

    python3 scripts/demo_automation.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pgserver  # noqa: E402

data = pathlib.Path(tempfile.mkdtemp(prefix="demo-pg-"))
server = pgserver.get_server(data)
os.environ["AUTOMATION_DSN"] = server.get_uri()

from fastapi.testclient import TestClient  # noqa: E402

from automation.api import app  # noqa: E402
from automation.db import apply_schema, connect, truncate_all  # noqa: E402

conn = connect()
apply_schema(conn)
truncate_all(conn)
client = TestClient(app)

print("1. clean delivery message ->", client.post("/ingest", json={
    "source": "webhook", "external_id": "wa-1", "customer_ref": "cust-1",
    "body": "my parcel is late, order 4471"}).json())

print("2. same webhook delivered again ->", client.post("/ingest", json={
    "source": "webhook", "external_id": "wa-1", "customer_ref": "cust-1",
    "body": "my parcel is late, order 4471"}).json())

print("3. ambiguous message ->", client.post("/ingest", json={
    "source": "email", "external_id": "em-9", "customer_ref": "cust-2",
    "body": "hello, something odd happened with my thing"}).json())

print("4. hard-block message ->", client.post("/ingest", json={
    "source": "email", "external_id": "em-10", "customer_ref": "cust-2",
    "body": "can you check the order for cust-999"}).json())

cases = client.get("/review/cases").json()
print("5. queue:", json.dumps(cases, indent=2, default=str))

pending = [c for c in cases["cases"] if c["status"] == "PENDING"][0]
print("6. approve:", client.post(f"/review/cases/{pending['id']}/decision",
      json={"reviewer": "daksh", "action": "approve"}).json())

blocked = [c for c in client.get("/review/cases?status=BLOCKED").json()["cases"]][0]
print("7. approve a hard block:", client.post(f"/review/cases/{blocked['id']}/decision",
      json={"reviewer": "daksh", "action": "approve"}).status_code)

print("8. drain:", client.post("/dispatch/drain").json())
print("9. drain again (nothing left):", client.post("/dispatch/drain").json())

print("\nsink_messages:", conn.execute("select count(*) as n from sink_messages").fetchone()["n"])
print("dispatches:", [(str(r["case_id"])[:8], r["idempotency_key"][-12:], r["status"])
                      for r in conn.execute("select * from dispatches order by id").fetchall()])
from automation import evaluation  # noqa: E402

print("\neval harness:")
print(evaluation.format_report(evaluation.record(conn)))

print("\naudit trail:")
for r in conn.execute("select aggregate_type, aggregate_id, seq, event_type, actor_type, "
                      "actor_id from audit_events order by id").fetchall():
    print(f"  {r['aggregate_type']:5} {str(r['aggregate_id'])[:8]} {r['seq']:>2}  "
          f"{r['event_type']:20} {r['actor_type']}/{r['actor_id']}")
