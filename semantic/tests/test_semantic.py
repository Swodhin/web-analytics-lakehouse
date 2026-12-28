"""Unit tests for the semantic layer. No Docker needed.

They run the real Ossie converter on the real model, then check the
post-processing that makes the output usable in Power BI Desktop.
"""

import pytest
import yaml

from ingestion.settings import ROOT
from semantic import build_powerbi as build
from semantic.publish_serving import OSSIE_MODEL, metric_queries, published_tables


@pytest.fixture(scope="module")
def bim() -> dict:
    return build.post_process(build.run_converter(build.OSSIE_MODEL), build.source_tables(build.OSSIE_MODEL))


def tables(bim: dict) -> dict:
    return {t["name"]: t for t in bim["model"]["tables"]}


# Dataset name in the Ossie model -> gold table it is a copy of.
GOLD_TABLES = {
    "sessions": "fct_sessions",
    "dates": "dim_date",
    "channels": "dim_channel",
    "devices": "dim_device",
    "geography": "dim_geography",
    "products": "dim_product",
    "product_daily": "agg_product_daily",
}


def test_converter_keeps_the_tables_the_joins_and_the_metric(bim):
    assert set(tables(bim)) == set(GOLD_TABLES)
    joins = {
        (r["fromTable"], r["fromColumn"], r["toTable"], r["toColumn"]) for r in bim["model"]["relationships"]
    }
    assert joins == {
        ("sessions", "session_date", "dates", "date_day"),
        ("sessions", "channel_key", "channels", "channel_key"),
        ("sessions", "device_key", "devices", "device_key"),
        ("sessions", "geography_key", "geography", "geography_key"),
        ("product_daily", "session_date", "dates", "date_day"),
        ("product_daily", "product_key", "products", "product_key"),
    }


def test_filters_flow_one_way(bim):
    """Guide v3, section 10: single-direction filters, from the dimension to the fact."""
    for r in bim["model"]["relationships"]:
        assert r.get("crossFilteringBehavior", "oneDirection") == "oneDirection"
        assert r.get("isActive", True)


def test_sessions_keep_their_metric(bim):
    (measure,) = tables(bim)["sessions"]["measures"]
    assert measure["name"] == "sessions_count"
    assert "COUNTROWS(sessions)" in measure["expression"]


def test_every_table_reads_postgres_serving_in_import_mode(bim):
    for table in bim["model"]["tables"]:
        (partition,) = table["partitions"]
        assert partition["mode"] == "import"
        m = "\n".join(partition["source"]["expression"])
        assert "PostgreSQL.Database(PostgresServer, PostgresDatabase)" in m
        assert f'Schema="serving", Item="{GOLD_TABLES[table["name"]]}"' in m


def test_placeholder_fabric_source_is_gone(bim):
    names = {e["name"] for e in bim["model"]["expressions"]}
    assert names == {"PostgresServer", "PostgresDatabase"}
    assert "onelake" not in build.render(bim).lower()


def test_dates_is_the_date_table(bim):
    dates = tables(bim)["dates"]
    assert dates["dataCategory"] == "Time"
    (key,) = [c for c in dates["columns"] if c.get("isKey")]
    assert key["name"] == "date_day"
    assert key["dataType"] == "dateTime"


def test_measures_are_formatted_and_grouped(bim):
    (measure,) = tables(bim)["sessions"]["measures"]
    assert measure["formatString"] == "#,0"
    assert measure["displayFolder"] == "Metrics"


def test_committed_model_is_up_to_date(bim):
    """The drift check: model.bim in Git must equal a fresh build of the YAML."""
    assert build.MODEL_BIM.read_text(encoding="utf-8") == build.render(bim)


def test_metric_sql_comes_from_ossie():
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    queries = metric_queries(model)
    assert queries == {
        "sessions_count": "SELECT SUM(CASE WHEN sessions.is_counted_session THEN 1 ELSE 0 END) "
        "FROM serving.fct_sessions AS sessions"
    }


def test_every_listed_column_exists_and_is_described_in_gold():
    """A dataset may only list columns that the gold model documents."""
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    published = published_tables(model)
    assert set(published) == set(GOLD_TABLES.values())
    for table, columns in published.items():
        gold = yaml.safe_load((ROOT / "dbt/models/gold" / f"{table}.yml").read_text(encoding="utf-8"))
        documented = {c["name"] for c in gold["models"][0]["columns"]}
        assert set(columns) <= documented, table


def test_keys_are_hidden_from_reports(bim):
    for table in tables(bim).values():
        for column in table["columns"]:
            if column["name"].endswith("_key"):
                assert column.get("isHidden"), f"{table['name']}.{column['name']}"


def test_every_metric_has_sql_and_dax():
    """Guide v3, section 8: each metric is written in both SQL and DAX."""
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    for metric in model["metrics"]:
        expression = metric["expression"]
        dialects = {d["dialect"] for d in expression.get("nonportable_dialects", [])}
        assert expression.get("sql"), metric["name"]
        assert "DAX" in dialects, metric["name"]
