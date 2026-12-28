"""Connection helpers and schema application."""
from __future__ import annotations

import os
import pathlib

import psycopg
from psycopg.rows import dict_row

SCHEMA_PATH = pathlib.Path(__file__).with_name("schema.sql")


def dsn() -> str:
    return os.environ.get("AUTOMATION_DSN", "")


def connect(conninfo: str | None = None) -> psycopg.Connection:
    return psycopg.connect(conninfo or dsn(), row_factory=dict_row, autocommit=False)


def apply_schema(conn: psycopg.Connection) -> None:
    sql = SCHEMA_PATH.read_text()
    with conn.transaction():
        conn.execute(sql)


def truncate_all(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute(
            "truncate sink_messages, audit_events, dispatches, review_decisions, "
            "review_cases, gate_results, proposals, jobs, processing_runs, inbound_messages "
            "restart identity cascade"
        )
