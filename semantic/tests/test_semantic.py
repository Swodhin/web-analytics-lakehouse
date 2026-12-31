"""Unit tests for the semantic layer. No Docker needed.

They run the real Ossie converter on the real model, then check the
post-processing that makes the output usable in Power BI Desktop.
"""

import json
import re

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
    assert set(tables(bim)) == set(GOLD_TABLES) | {build.COMPARISON_TABLE}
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


COMPARED = (
    "sessions",
    "users",
    "purchases",
    "revenue",
    "average_order_value",
    "conversion_rate",
    "bounce_rate",
    "drop_after_product_view",
    "drop_after_cart",
    "drop_after_checkout",
    "cart_abandonment",
    "product_views",
    "units_sold",
    "product_revenue",
)
COMPARISON_METRICS = {
    f"{metric}_{suffix}" for metric in COMPARED for suffix in ("this_month", "previous_month", "change")
}


def test_every_metric_becomes_a_measure(bim):
    assert set(measures(bim)) == COMPARISON_METRICS | {
        "sessions_count",
        "users",
        "bounce_rate",
        "conversion_rate",
        "revenue",
        "average_order_value",
        "cart_abandonment",
        "purchases",
        "sessions_product_view",
        "sessions_cart",
        "sessions_checkout",
        "sessions_purchase",
        "product_view_rate",
        "cart_rate",
        "checkout_rate",
        "drop_after_product_view",
        "drop_after_cart",
        "drop_after_checkout",
        "product_views_count",
        "cart_adds_count",
        "units_sold_count",
        "product_revenue",
    }
    assert "COUNTROWS(sessions)" in str(measures(bim)["sessions_count"]["expression"])


def test_every_table_reads_postgres_serving_in_import_mode(bim):
    for table in bim["model"]["tables"]:
        if table["name"] == build.COMPARISON_TABLE:
            continue  # row names only, no data
        (partition,) = table["partitions"]
        assert partition["mode"] == "import"
        m = "\n".join(partition["source"]["expression"])
        assert "PostgreSQL.Database(PostgresServer, PostgresDatabase)" in m
        assert f'Schema="serving", Item="{GOLD_TABLES[table["name"]]}"' in m


def test_placeholder_fabric_source_is_gone(bim):
    names = {e["name"] for e in bim["model"]["expressions"]}
    assert names == {"PostgresServer", "PostgresDatabase"}
    assert "onelake" not in build.render(bim).lower()


def test_month_label_is_in_date_order(bim):
    (label,) = [c for c in tables(bim)["dates"]["columns"] if c["name"] == "month_label"]
    assert label["sortByColumn"] == "year_month"


def test_dates_is_the_date_table(bim):
    dates = tables(bim)["dates"]
    assert dates["dataCategory"] == "Time"
    (key,) = [c for c in dates["columns"] if c.get("isKey")]
    assert key["name"] == "date_day"
    assert key["dataType"] == "dateTime"


def test_measures_are_formatted_and_grouped(bim):
    for name, measure in measures(bim).items():
        assert measure["formatString"] == build.MEASURE_FORMATS[name]
        assert measure["displayFolder"] == ("Month comparison" if name in COMPARISON_METRICS else "Metrics")


def test_committed_model_is_up_to_date(bim):
    """The drift check: model.bim in Git must equal a fresh build of the YAML."""
    assert build.MODEL_BIM.read_text(encoding="utf-8") == build.render(bim)


def test_metric_sql_comes_from_ossie():
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    queries = metric_queries(model)
    assert queries["revenue"] == "SELECT SUM(sessions.revenue_usd) FROM serving.fct_sessions AS sessions"


SESSIONS = """
    (VALUES (DATE '2016-12-01', 'ann', true, true,  false, false, false, false, 0, 0.00),
            (DATE '2016-12-31', 'ann', true, false, true,  true,  true,  true,  2, 30.00),
            (DATE '2017-01-01', 'bob', true, false, true,  true,  false, false, 0, 0.00),
            (DATE '2017-01-31', 'cat', true, false, false, false, true,  true,  1, 15.00))
    AS sessions(session_date, visitor_key, is_counted_session, is_bounce, reached_product_view, reached_cart,
                reached_checkout, reached_purchase, transactions, revenue_usd)
"""

PRODUCT_DAYS = """
    (VALUES (DATE '2016-12-31', 'mug', 5, 1, 3, 44.50),
            (DATE '2017-01-31', 'hat', 7, 3, 0, 0.00))
    AS product_daily(session_date, product_key, product_views, adds_to_cart, units_sold, product_revenue_usd)
"""


def metric_values(where: str = "true") -> dict:
    """Every metric's SQL, run by DuckDB on a few made-up sessions."""
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect()
    con.execute("CREATE SCHEMA serving")
    con.execute(f"CREATE TABLE serving.fct_sessions AS SELECT * FROM {SESSIONS} WHERE {where}")  # noqa: S608
    con.execute(f"CREATE TABLE serving.agg_product_daily AS SELECT * FROM {PRODUCT_DAYS} WHERE {where}")  # noqa: S608
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    values = {name: con.execute(sql).fetchone()[0] for name, sql in metric_queries(model).items()}
    return {name: None if value is None else float(value) for name, value in values.items()}


def test_metric_sql_gives_the_right_numbers():
    """Four visits by three visitors: one bounce, two purchases, two carts of which one was bought."""
    values = metric_values()
    assert {name: value for name, value in values.items() if name not in COMPARISON_METRICS} == {
        "sessions_count": 4,
        "users": 3,
        "bounce_rate": 0.25,
        "conversion_rate": 0.5,
        "revenue": 45,
        "average_order_value": 15,
        "cart_abandonment": 0.5,
        "purchases": 3,
        "sessions_product_view": 2,
        "sessions_cart": 2,
        "sessions_checkout": 2,
        "sessions_purchase": 2,
        "product_view_rate": 0.5,
        "cart_rate": 0.5,
        "checkout_rate": 0.5,
        "drop_after_product_view": 0,
        "drop_after_cart": 0.5,
        "drop_after_checkout": 0,
        "product_views_count": 12,
        "cart_adds_count": 4,
        "units_sold_count": 3,
        "product_revenue": 44.5,
    }


def test_month_comparison_sql_works_across_new_year():
    """January 2017 against December 2016: two visits in each month."""
    values = metric_values()
    columns = ("previous_month", "this_month", "change")
    assert {metric: tuple(values[f"{metric}_{c}"] for c in columns) for metric in COMPARED} == {
        "sessions": (2, 2, 0),
        "users": (1, 2, 1),
        "average_order_value": (15, 15, 0),
        "purchases": (2, 1, -0.5),
        "revenue": (30, 15, -0.5),
        "conversion_rate": (0.5, 0.5, 0),
        "bounce_rate": (0.5, 0, -0.5),
        "drop_after_product_view": (0, 0, 0),
        "drop_after_cart": (0, 1, 1),
        "drop_after_checkout": (0, 0, 0),
        "cart_abandonment": (0, 1, 1),
        "product_views": (5, 7, pytest.approx(0.4)),
        "units_sold": (3, 0, -1),
        "product_revenue": (44.5, 0, -1),
    }


def test_month_comparison_is_blank_without_the_month_before():
    values = metric_values("session_date < DATE '2017-01-01'")
    for metric in COMPARED:
        assert values[f"{metric}_this_month"] is not None, metric
        assert values[f"{metric}_previous_month"] is None, metric
        assert values[f"{metric}_change"] is None, metric


def test_comparison_table_only_uses_ossie_metrics(bim):
    """The table's measures pick and format metrics. They must not calculate anything new."""
    text = str(tables(bim)[build.COMPARISON_TABLE]["measures"])
    for metric in COMPARED:
        assert f"[{metric}_change]" in text, metric
    for _, metric, *_ in build.COMPARISON_ROWS:
        assert f"[{metric}_this_month]" in text, metric
        assert f"[{metric}_previous_month]" in text, metric
    text = text.replace("CALCULATE(MAX(dates[date_day])", "")  # finds the month, not a metric
    for function in ("CALCULATE", "SUM(", "COUNT", "DIVIDE"):
        assert function not in text, function


def test_rates_are_blank_when_there_is_nothing_to_divide_by():
    values = metric_values("false")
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


def fields_used(node, aliases=None):
    """Every (kind, table, name) a report visual refers to. A saved filter names its tables by alias."""
    aliases = aliases or {}
    if isinstance(node, dict):
        if isinstance(node.get("From"), list):
            aliases = {source["Name"]: source["Entity"] for source in node["From"]}
        for kind in ("Measure", "Column"):
            if isinstance(node.get(kind), dict) and "Property" in node[kind]:
                source = node[kind]["Expression"]["SourceRef"]
                table = source["Entity"] if "Entity" in source else aliases[source["Source"]]
                yield kind, table, node[kind]["Property"]
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from fields_used(item, aliases)


def test_pages_take_every_colour_from_the_theme():
    """A new theme must change every page, so no page may hold a colour of its own."""
    pages = list((ROOT / "powerbi/ga_analytics.Report/definition/pages").glob("**/*.json"))
    assert pages
    for path in pages:
        assert not re.findall(r"#[0-9A-Fa-f]{6}\b", path.read_text(encoding="utf-8")), path


def test_report_only_uses_fields_in_the_model(bim):
    """A metric or column renamed in the Ossie model must be renamed in the report too."""
    known = {("Column", t["name"], c["name"]) for t in bim["model"]["tables"] for c in t["columns"]}
    known |= {
        ("Measure", t["name"], m["name"]) for t in bim["model"]["tables"] for m in t.get("measures", [])
    }
    visuals = list((ROOT / "powerbi/ga_analytics.Report/definition/pages").glob("*/visuals/*/visual.json"))
    assert visuals
    for path in visuals:
        # Fields put on the visual, and measures used for titles, change lines and colours.
        # Also the choice saved in a slicer. Not the filters in filterConfig.
        visual = json.loads(path.read_text(encoding="utf-8"))["visual"]
        parts = [visual.get(part, {}) for part in ("query", "objects", "visualContainerObjects")]
        assert set(fields_used(parts)) <= known, path.parent.name
