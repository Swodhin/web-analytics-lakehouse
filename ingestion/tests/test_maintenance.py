"""Unit tests for the weekly maintenance. No Docker needed: the rules for what
may be deleted are plain functions, and a DuckLake on local disk stands in for the lake."""

from datetime import UTC, date, datetime, timedelta

import duckdb
import pytest

from ingestion import maintenance as m
from ingestion.time_travel import last_per_day

NOW = datetime(2027, 1, 3, tzinfo=UTC)
OLD, NEW = NOW - timedelta(days=10), NOW - timedelta(hours=1)
LIMIT = NOW - timedelta(days=m.KEEP_FILES_DAYS)


def test_only_old_files_that_nothing_uses_are_removed():
    stored = {"used": (OLD, 1), "unused": (OLD, 20), "just-written": (NEW, 3)}
    assert m.unused_files(stored, ["used"], LIMIT) == {"unused": 20}


def test_nothing_is_removed_when_a_used_file_is_not_in_the_listing():
    """For example when paths are written in two ways: every file would look unused."""
    with pytest.raises(RuntimeError, match="not found in storage"):
        m.unused_files({"s3://b/a": (OLD, 1)}, ["s3a://b/a"], LIMIT)


@pytest.mark.parametrize("after", [{"t": (2, 5)}, {"t": (1, 6)}, {}])
def test_changed_rows_are_noticed(after):
    with pytest.raises(m.DataChangedError):
        m.check_same({"t": (1, 5)}, after)


def test_month_start():
    assert m.month_start(0) == date(1970, 1, 1)
    assert m.month_start(563) == date(2016, 12, 1)


def test_last_per_day_keeps_the_last_version_of_each_day():
    day = datetime(2026, 12, 24, tzinfo=UTC)
    versions = [(1, day), (2, day + timedelta(hours=5)), (3, day + timedelta(days=1))]
    assert [v for v, _ in last_per_day(versions)] == [2, 3]


@pytest.fixture
def con(tmp_path):
    con = duckdb.connect()
    con.install_extension("ducklake")
    con.load_extension("ducklake")
    con.execute(f"ATTACH 'ducklake:{tmp_path / 'catalog.db'}' AS lake (DATA_PATH '{tmp_path / 'files'}')")
    con.execute("CREATE SCHEMA lake.silver")
    con.execute("CREATE TABLE lake.silver.slv_sessions (day INTEGER, id BIGINT)")
    for day in range(6):
        con.execute("INSERT INTO lake.silver.slv_sessions SELECT ?, range FROM range(1000)", [day])
    return con


def test_lake_keeps_every_row_through_merge_expire_and_clean(con, tmp_path):
    before = m.lake_fingerprint(con)
    later = datetime.now(UTC) + timedelta(days=1)
    m.merge_lake(con, dry_run=False)
    assert m.lake_files(con)[0] == 1
    m.expire_lake(con, later, dry_run=False)
    m.clean_lake(con, later, dry_run=False)
    assert m.lake_fingerprint(con) == before
    assert before["silver.slv_sessions"][0] == 6000
    assert len(list((tmp_path / "files").rglob("*.parquet"))) == 1


def test_dry_run_changes_nothing(con, tmp_path):
    later = datetime.now(UTC) + timedelta(days=1)
    versions = con.execute("SELECT count(*) FROM lake.snapshots()").fetchone()
    files = sorted((tmp_path / "files").rglob("*.parquet"))
    m.merge_lake(con, dry_run=True)
    m.expire_lake(con, later, dry_run=True)
    m.clean_lake(con, later, dry_run=True)
    assert con.execute("SELECT count(*) FROM lake.snapshots()").fetchone() == versions
    assert sorted((tmp_path / "files").rglob("*.parquet")) == files
