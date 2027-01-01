"""query_metric builds the right SQL from Ossie, and wrong requests get a clear error."""

import pytest
import yaml

from agent import config
from agent.compiler import Request
from agent.ossie import Ossie, QuestionError
from semantic.publish_serving import OSSIE_MODEL


def rows(analyst, *args, **kwargs):
    return analyst.query_metric(Request(*args, **kwargs))["rows"]


def test_totals_use_the_power_bi_formats(analyst):
    assert rows(analyst, ["revenue", "purchases", "sessions_count", "users", "conversion_rate"]) == [
        ["$90.50", "4", "5", "4", "60.00%"]
    ]


def test_metric_and_field_synonyms_from_ossie_work(analyst):
    assert rows(analyst, ["sales"], ["channel"]) == [["Organic Search", "$80.00"], ["Direct", "$10.50"]]


def test_filters_dates_and_the_spelling_of_the_data(analyst):
    filters = [{"field": "country", "op": "=", "value": "united states"}]
    assert rows(analyst, ["revenue"], filters=filters, start_date="2017-03-01") == [["$60.50"]]
    assert rows(analyst, ["visits"], filters=[{"field": "is_mobile", "op": "=", "value": True}]) == [["3"]]
    quoted = [{"field": "country", "op": "in", "value": ["Côte d'Ivoire"]}]
    assert rows(analyst, ["visits"], filters=quoted) == [["2"]]


def test_months_come_in_order(analyst):
    assert rows(analyst, ["revenue"], ["year_month"]) == [["2017-02", "$30.00"], ["2017-03", "$60.50"]]


def test_compare_two_periods(analyst):
    result = analyst.query_metric(
        Request(
            ["revenue", "conversion_rate"],
            start_date="2017-03-01",
            end_date="2017-03-31",
            compare_start_date="2017-02-01",
            compare_end_date="2017-02-28",
        )
    )
    assert dict(zip(result["columns"], result["rows"][0], strict=True)) == {
        "revenue": "$60.50",
        "revenue_before": "$30.00",
        "revenue_change": "$30.50",
        "revenue_change_pct": "+101.7%",
        "conversion_rate": "66.67%",
        "conversion_rate_before": "50.00%",
        "conversion_rate_change": "+16.67 points",
    }
    assert "31 days and 28 days" in result["notes"][0]


def test_filter_on_a_metric(analyst):
    wanted = [{"field": "sessions_count", "op": ">=", "value": 3}]
    assert rows(analyst, ["conversion_rate", "sessions_count"], ["country"], wanted) == [
        ["United States", "100.00%", "3"]
    ]


def test_limit_says_that_rows_are_missing(analyst):
    result = analyst.query_metric(Request(["revenue"], ["channel"], limit=1))
    assert len(result["rows"]) == 1 and result["more_rows"]
    assert len(rows(analyst, ["revenue"], ["date_day"], limit=10_000)) <= config.MAX_ROWS


@pytest.mark.parametrize(
    ("request_", "reason"),
    [
        (Request(["profit"]), "no metric 'profit'"),
        (Request(["revenue_change"]), "only works for the newest month"),
        (Request(["revenue", "product_revenue"]), "separate calls"),
        (Request(["product_revenue"], ["channel"]), "cannot be split or filtered by channels"),
        (Request(["revenue"], ["visitor_key"]), "no field 'visitor_key'"),
        (Request(["revenue"], start_date="2019-01-01"), "after end_date"),
        (Request(["revenue"], start_date="2019-01-01", end_date="2019-02-01"), "no data for 2019-01-01"),
        (Request(["revenue"], start_date="March"), "must look like"),
        (
            Request(["revenue"], filters=[{"field": "country", "op": "=", "value": "Untied States"}]),
            "Closest: United States",
        ),
        (
            Request(["revenue"], filters=[{"field": "hits", "op": "=", "value": "1 OR 1=1"}]),
            "not a Integer value",
        ),
        (
            Request(["revenue"], filters=[{"field": "country", "op": "; DROP", "value": "x"}]),
            "Unknown operator",
        ),
        (Request(["users"], filters=[{"field": "users", "op": "=", "value": 2}]), "with >, >=, < or <="),
        (Request(["users"], filters=[{"field": "users", "value": 2}]), "with >, >=, < or <="),
        (Request(["revenue"], filters=[{"field": "country", "value": "United States"}]), "Unknown operator"),
        (Request(["revenue"], order_by="1; DROP TABLE x"), "no field"),
    ],
)
def test_wrong_requests_get_a_reason(analyst, request_, reason):
    with pytest.raises(QuestionError, match=reason):
        analyst.query_metric(request_)


def test_part_of_a_period_is_cut_and_said(analyst):
    result = analyst.query_metric(Request(["revenue"], start_date="2016-01-01", end_date="2017-02-28"))
    assert result["start_date"] == "2017-02-01"
    assert "Only 2017-02-01 to 2017-02-28 is loaded" in result["notes"][0]


def test_explain_shows_sql_dates_and_version(analyst):
    analyst.query_metric(Request(["revenue"]))
    explained = analyst.explain_result()
    assert "SUM(sessions.revenue_usd) AS revenue" in explained["sql"]
    assert explained["data_loaded"] == "2017-02-01 to 2017-03-31"
    assert explained["ossie_version"] == analyst.ossie.version


def test_a_metric_changed_in_ossie_changes_in_the_agent(analyst, tmp_path):
    """Acceptance criterion: the agent holds no formula of its own."""
    model = yaml.safe_load(OSSIE_MODEL.read_text(encoding="utf-8"))
    (revenue,) = [m for m in model["metrics"] if m["name"] == "revenue"]
    revenue["expression"]["sql"] = "2 * SUM(sessions.revenue_usd)"
    changed = tmp_path / "changed.yaml"
    changed.write_text(yaml.safe_dump(model), encoding="utf-8")
    old_version = analyst.ossie.version
    analyst.ossie = Ossie(changed)
    assert rows(analyst, ["revenue"]) == [["$181.00"]]
    assert analyst.ossie.version != old_version
