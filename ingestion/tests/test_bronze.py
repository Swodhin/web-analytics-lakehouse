"""Unit tests for the bronze conversion. No Docker needed: these check the
pure function that prepares rows; the Docker e2e test (`make spike`) checks
the Iceberg write itself."""

from datetime import UTC, date, datetime

import pyarrow as pa
import pytest

from ingestion.bronze import source_table_name, to_bronze
from ingestion.synthetic.generate_ga_sessions import SCHEMA, day_table

DAY = date(2016, 11, 1)
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def raw() -> pa.Table:
    return day_table(DAY)


def test_text_date_becomes_a_real_date(raw):
    out = to_bronze(raw, DAY, "ga_sessions_20161101", "b1", NOW)
    assert out.schema.field("date").type == pa.date32()
    assert set(out["date"].to_pylist()) == {DAY}


def test_lineage_columns_are_added(raw):
    out = to_bronze(raw, DAY, "ga_sessions_20161101", "b1", NOW)
    assert out.column_names[-3:] == ["_ingested_at", "_source_table", "_batch_id"]
    assert set(out["_batch_id"].to_pylist()) == {"b1"}
    assert set(out["_source_table"].to_pylist()) == {"ga_sessions_20161101"}
    assert set(out["_ingested_at"].to_pylist()) == {NOW}


def test_everything_else_is_kept_as_received(raw):
    out = to_bronze(raw, DAY, "ga_sessions_20161101", "b1", NOW)
    assert len(out) == len(raw)
    for name in SCHEMA.names:
        if name != "date":
            assert out.schema.field(name).type == raw.schema.field(name).type
            assert out[name].equals(raw[name]), name


def test_rows_from_another_date_are_refused(raw):
    with pytest.raises(ValueError, match="not dated 2016-11-02"):
        to_bronze(raw, date(2016, 11, 2), "ga_sessions_20161102", "b1", NOW)


def test_unparseable_date_is_refused(raw):
    broken = raw.set_column(
        raw.schema.get_field_index("date"), "date", pa.array(["2016-11-01"] * len(raw), pa.string())
    )
    with pytest.raises(ValueError, match="not dated"):
        to_bronze(broken, DAY, "ga_sessions_20161101", "b1", NOW)


def test_source_table_name():
    assert source_table_name(DAY) == "ga_sessions_20161101"
