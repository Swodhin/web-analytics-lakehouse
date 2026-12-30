"""Unit tests for the semantic layer. No Docker needed.

They run the real Ossie converter on the real model, then check the
post-processing that makes the output usable in Power BI Desktop.
"""

import json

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


def measures(bim: dict) -> dict:
    return {m["name"]: m for m in tables(bim)["sessions"]["measures"]}


def test_all_seven_metrics_become_measures(bim):
    assert set(measures(bim)) == {
        "sessions_count",
        "users",
        "bounce_rate",
        "conversion_rate",
        "revenue",
        "average_order_value",
        "cart_abandonment",
    }
    assert "COUNTROWS(sessions)" in str(measures(bim)["sessions_count"]["expression"])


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
    for name, measure in measures(bim).items():
        assert measure["formatString"] == build.MEASURE_FORMATS[name]
        assert measure["displayFolder"] == "Metrics"


def test_committed_model_is_up_to_date(bim):
    """The drift check: model.bim in Git must equal a fresh build of the YAML."""
    assert build.MODEL_BIM.read_text(encoding="utf-8") == build.render(bim)


def test_metric_sql_comes_from_ossie():
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    queries = metric_queries(model)
    assert queries["revenue"] == "SELECT SUM(sessions.revenue_usd) FROM serving.fct_sessions AS sessions"


SESSIONS = """
    (VALUES ('ann', true, true,  false, false, 0, 0.00),
            ('ann', true, false, true,  true,  2, 30.00),
            ('bob', true, false, true,  false, 0, 0.00),
            ('cat', true, false, false, true,  1, 15.00))
    AS sessions(visitor_key, is_counted_session, is_bounce, reached_cart, reached_purchase,
                transactions, revenue_usd)
"""


def metric_values(rows: str) -> dict:
    """Every metric's SQL, run by DuckDB on a few made-up sessions."""
    duckdb = pytest.importorskip("duckdb")
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    return {
        m["name"]: duckdb.sql(f"SELECT {m['expression']['sql']} FROM {rows}").fetchone()[0]  # noqa: S608 (own YAML)
        for m in model["metrics"]
    }


def test_metric_sql_gives_the_right_numbers():
    """Four visits by three visitors: one bounce, two purchases, two carts of which one was bought."""
    assert {name: float(value) for name, value in metric_values(SESSIONS).items()} == {
        "sessions_count": 4,
        "users": 3,
        "bounce_rate": 0.25,
        "conversion_rate": 0.5,
        "revenue": 45,
        "average_order_value": 15,
        "cart_abandonment": 0.5,
    }


def test_rates_are_blank_when_there_is_nothing_to_divide_by():
    values = metric_values(f"(SELECT * FROM {SESSIONS} WHERE false) AS sessions")  # noqa: S608 (fixed text)
    for name in ("bounce_rate", "conversion_rate", "average_order_value", "cart_abandonment"):
        assert values[name] is None, name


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


def fields_used(node):
    """Every (kind, table, name) a report visual refers to."""
    if isinstance(node, dict):
        for kind in ("Measure", "Column"):
            if isinstance(node.get(kind), dict) and "Property" in node[kind]:
                yield kind, node[kind]["Expression"]["SourceRef"]["Entity"], node[kind]["Property"]
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from fields_used(item)


def test_report_only_uses_fields_in_the_model(bim):
    """A metric or column renamed in the Ossie model must be renamed in the report too."""
    known = {("Column", t["name"], c["name"]) for t in bim["model"]["tables"] for c in t["columns"]}
    known |= {
        ("Measure", t["name"], m["name"]) for t in bim["model"]["tables"] for m in t.get("measures", [])
    }
    visuals = list((ROOT / "powerbi/ga_analytics.Report/definition/pages").glob("*/visuals/*/visual.json"))
    assert visuals
    for path in visuals:
        # Only the fields put on the visual; filters may refer to tables by a short alias.
        query = json.loads(path.read_text(encoding="utf-8"))["visual"].get("query", {})
        assert set(fields_used(query)) <= known, path.parent.name
