"""Unit tests for the copy from gold to serving. No Docker needed: two DuckDB
databases in memory stand in for the lake and for PostgreSQL."""

import duckdb
import pytest

from semantic import publish_serving
from semantic.publish_serving import missing_columns, publish

TABLES = {"dim_device": ["device_key", "browser"], "fct_sessions": ["session_key"]}


@pytest.fixture
def con():
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS lake")
    con.execute("ATTACH ':memory:' AS pg")
    con.execute("CREATE SCHEMA lake.gold")
    con.execute(
        "CREATE TABLE lake.gold.dim_device AS SELECT 'd1' AS device_key, 'Chrome' AS browser, 1 AS extra"
    )
    con.execute("CREATE TABLE lake.gold.fct_sessions AS SELECT range AS session_key FROM range(3)")
    return con


def rows(con, table: str) -> list:
    return con.execute(f"SELECT * FROM pg.serving.{table} ORDER BY 1").fetchall()


def test_publish_copies_only_the_listed_columns_and_can_run_twice(con):
    for _ in range(2):
        assert publish(con, TABLES) == {"dim_device": 1, "fct_sessions": 3}
        assert rows(con, "dim_device") == [("d1", "Chrome")]
        assert rows(con, "fct_sessions") == [(0,), (1,), (2,)]


def test_publish_picks_up_new_gold_rows(con):
    publish(con, TABLES)
    con.execute("INSERT INTO lake.gold.fct_sessions VALUES (3)")
    assert publish(con, TABLES)["fct_sessions"] == 4


def test_a_failed_copy_keeps_every_old_table(con):
    """dim_device is copied first. When fct_sessions then fails, dim_device must go back too."""
    publish(con, TABLES)
    con.execute("UPDATE lake.gold.dim_device SET browser = 'Safari'")
    con.execute("DROP TABLE lake.gold.fct_sessions")
    with pytest.raises(duckdb.Error):
        publish(con, TABLES)
    assert rows(con, "dim_device") == [("d1", "Chrome")]
    assert len(rows(con, "fct_sessions")) == 3


def test_missing_columns_names_what_gold_does_not_have(con):
    assert missing_columns(con, TABLES) == []
    assert missing_columns(con, {"dim_device": ["device_key", "colour"], "dim_page": ["page_key"]}) == [
        "gold.dim_device.colour",
        "gold.dim_page.page_key",
    ]


@pytest.mark.parametrize(
    ("missing", "arguments", "exit_code"),
    [([], ["--check-only"], 0), (["gold.t.c"], ["--check-only"], 1), (["gold.t.c"], [], 1)],
)
def test_checks_never_copy(monkeypatch, missing, arguments, exit_code):
    called = []
    monkeypatch.setattr(publish_serving, "load_env", dict)
    monkeypatch.setattr(publish_serving, "connect", lambda env: None)
    monkeypatch.setattr(publish_serving, "missing_columns", lambda con, tables: missing)
    monkeypatch.setattr(publish_serving, "publish", lambda con, tables: called.append(1) or {})
    assert publish_serving.main(arguments) == exit_code
    assert not called
