from pathlib import Path
import sys

import pytest

from post_relay.db import (
    apply_hosted_postgres_schema,
    connect_db,
    connect_hosted_runtime_db,
    connect_postgres_db,
    hosted_postgres_schema_statements,
    initialize_db,
    initialize_hosted_runtime_db,
    render_hosted_postgres_schema_sql,
    resolve_database_target,
)


def test_initialize_db_creates_core_tables(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"

    connection = connect_db(db_path)
    initialize_db(connection)

    table_names = {
        row[0]
        for row in connection.execute(
            "select name from sqlite_master where type = 'table' order by name"
        )
    }

    assert "photo_sources" in table_names
    assert "photos" in table_names
    assert "candidate_groups" in table_names
    assert "candidate_group_items" in table_names
    assert "drafts" in table_names
    assert "approvals" in table_names
    assert "lightroom_connections" in table_names
    assert "lightroom_ingest_sessions" in table_names


def test_resolve_database_target_supports_sqlite_and_postgres_urls():
    sqlite_target = resolve_database_target("sqlite:///:memory:")
    postgres_target = resolve_database_target("postgresql://user:pass@db.example.com:5432/postrelay")

    assert sqlite_target.backend == "sqlite"
    assert sqlite_target.sqlite_uri is False
    assert sqlite_target.sqlite_connect_value == ":memory:"
    assert postgres_target.backend == "postgres"
    assert postgres_target.original == "postgresql://user:pass@db.example.com:5432/postrelay"


def test_connect_db_accepts_sqlite_memory_url_and_rejects_postgres_runtime():
    memory_connection = connect_db("sqlite:///:memory:")
    row = memory_connection.execute("select 1").fetchone()

    assert row == (1,)

    with pytest.raises(ValueError, match="Postgres runtime connections are not wired"):
        connect_db("postgresql://user:pass@db.example.com:5432/postrelay")


def test_render_hosted_postgres_schema_sql_contains_hosted_foundation_tables():
    statements = hosted_postgres_schema_statements()
    schema_sql = render_hosted_postgres_schema_sql()

    assert any("create table if not exists accounts" in statement for statement in statements)
    assert any("create table if not exists hosted_publish_attempts" in statement for statement in statements)
    assert any("encrypted_token bytea not null" in statement for statement in statements)
    assert "created_at timestamptz not null default now()" in schema_sql
    assert "claim_worker_id text" in schema_sql
    assert "create index if not exists idx_hosted_publish_attempts_claim_expires" in schema_sql
    assert "insert into hosted_meta_key_versions" in schema_sql


def test_connect_postgres_db_requires_driver_when_no_connect_fn(monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)

    with pytest.raises(RuntimeError, match="psycopg is required"):
        connect_postgres_db("postgresql://user:pass@db.example.com:5432/postrelay")


def test_apply_hosted_postgres_schema_executes_all_statements_and_commits():
    executed: list[str] = []

    class FakeCursor:
        def execute(self, statement):
            executed.append(statement.strip())

        def close(self):
            return None

    class FakeConnection:
        def __init__(self):
            self.committed = False
            self.closed = False

        def cursor(self):
            return FakeCursor()

        def commit(self):
            self.committed = True

        def rollback(self):
            raise AssertionError("rollback should not be called on successful schema apply")

        def close(self):
            self.closed = True

    fake_connection = FakeConnection()

    apply_hosted_postgres_schema(
        "postgresql://user:pass@db.example.com:5432/postrelay",
        connect_fn=lambda _url: fake_connection,
    )

    assert executed == hosted_postgres_schema_statements()
    assert fake_connection.committed is True
    assert fake_connection.closed is True


def test_connect_hosted_runtime_db_selects_sqlite_and_postgres_targets(tmp_path: Path):
    sqlite_connection = connect_hosted_runtime_db(tmp_path / "runtime.sqlite")
    sqlite_row = sqlite_connection.execute("select 1").fetchone()

    raw_connections: list[FakeRuntimeConnection] = []

    def fake_connect(_url: str):
        connection = FakeRuntimeConnection()
        raw_connections.append(connection)
        return connection

    postgres_connection = connect_hosted_runtime_db(
        "postgresql://user:pass@db.example.com:5432/postrelay",
        connect_fn=fake_connect,
    )
    postgres_connection.execute("select ?, '?'", (1,))

    assert sqlite_row == (1,)
    assert raw_connections[0].executed[0] == ("select %s, '?'", (1,))


def test_initialize_hosted_runtime_db_uses_hosted_postgres_schema_for_postgres_targets():
    raw_connection = FakeRuntimeConnection()
    connection = connect_postgres_db(
        "postgresql://user:pass@db.example.com:5432/postrelay",
        connect_fn=lambda _url: raw_connection,
    )

    initialize_hosted_runtime_db(connection)

    assert raw_connection.executed == [(statement, None) for statement in hosted_postgres_schema_statements()]
    assert raw_connection.committed is True


class FakeRuntimeCursor:
    def __init__(self, connection: "FakeRuntimeConnection"):
        self._connection = connection
        self.rowcount = 0

    def execute(self, statement, params=None):
        self._connection.executed.append((statement.strip(), params))
        self.rowcount = 1

    def executemany(self, statement, params_seq):
        self._connection.executed.append((statement.strip(), list(params_seq)))
        self.rowcount = len(list(params_seq))

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def close(self):
        return None


class FakeRuntimeConnection:
    def __init__(self):
        self.executed: list[tuple[str, object]] = []
        self.committed = False

    def cursor(self):
        return FakeRuntimeCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        raise AssertionError("rollback should not be called in these tests")

    def close(self):
        return None
