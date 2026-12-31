"""Generate the Power BI semantic model from the Ossie model (guide v3, section 10).

    semantic/ga_analytics.ossie.yaml
        -> Ossie Microsoft converter (ossie-microsoft export)
        -> post-processing (below)
        -> powerbi/ga_analytics.SemanticModel/model.bim

Never edit model.bim by hand: this script overwrites it. Change the YAML.

Why post-processing is needed (the converter's output is a starting point):
  1. Data source. The converter can only connect tables to Snowflake or to a
     placeholder Fabric "Direct Lake" source. We point every table at our
     PostgreSQL `serving` schema, in Import mode, through two parameters
     (PostgresServer, PostgresDatabase) that you can change in Power BI.
  2. Date table. `dates` is marked as the model's date table.
  3. Measures. The converter puts every measure on the first table. We keep
     them there, give them a number format and group them in a folder.
  4. Month comparison. A table visual cannot show metrics as rows, so a small
     `month_comparison` table lists the row names, and three measures on it pick
     and format the matching Ossie metric. The page's titles and change lines
     are text measures there too. They only lay out numbers: every formula
     stays in the YAML.

The converter must report nothing unexpected: any warning not listed in
EXPECTED_WARNINGS stops the build, so a converter change cannot quietly
degrade the model.

Run:
    python -m semantic.build_powerbi            # write the model
    python -m semantic.build_powerbi --check    # CI: fail if model.bim is out of date
    (Windows PowerShell: .\\.venv\\Scripts\\python.exe -m semantic.build_powerbi)
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from ingestion.settings import ROOT

OSSIE_MODEL = ROOT / "semantic" / "ga_analytics.ossie.yaml"
SEMANTIC_MODEL_DIR = ROOT / "powerbi" / "ga_analytics.SemanticModel"
MODEL_BIM = SEMANTIC_MODEL_DIR / "model.bim"

# Where Power BI Desktop finds the data. Defaults match .env.example; change
# them in Power BI under Transform data > Edit parameters, not here.
POSTGRES_SERVER = "localhost:5432"
POSTGRES_DATABASE = "ducklake"
SERVING_SCHEMA = "serving"

DATE_TABLE = "dates"
DATE_COLUMN = "date_day"
MEASURE_FORMATS = {
    "Conversion rate shown": "0.00%",
    "Sessions shown": "#,0",
    "sessions_count": "#,0",
    "users": "#,0",
    "bounce_rate": "0.00%",
    "conversion_rate": "0.00%",
    "revenue": "$#,0.00",
    "average_order_value": "$#,0.00",
    "cart_abandonment": "0.00%",
    "purchases": "#,0",
    "sessions_product_view": "#,0",
    "sessions_cart": "#,0",
    "sessions_checkout": "#,0",
    "sessions_purchase": "#,0",
    "product_view_rate": "0.0%",
    "cart_rate": "0.0%",
    "checkout_rate": "0.0%",
    "drop_after_product_view": "0.0%",
    "drop_after_cart": "0.0%",
    "drop_after_checkout": "0.0%",
    "product_views_count": "#,0",
    "cart_adds_count": "#,0",
    "units_sold_count": "#,0",
    "product_revenue": "$#,0",
}
MEASURE_FOLDER = "Metrics"

# Rows of the month comparison table: name shown, metric prefix, format of a
# month, and the decimals of a change in points (None: the change is a percentage).
COMPARISON_TABLE = "month_comparison"
COMPARISON_FOLDER = "Month comparison"
COMPARISON_ROWS = (
    ("Sessions", "sessions", "#,0", None),
    ("Purchases", "purchases", "#,0", None),
    ("Revenue", "revenue", "$#,0", None),
    ("Conversion rate", "conversion_rate", "0.00%", 2),
    ("Bounce rate", "bounce_rate", "0.0%", 1),
)
# Metrics shown as headline numbers with the change under them, but not in the table.
HEADLINE_ONLY_ROWS = (
    ("Users", "users", "#,0", None),
    ("Average order value", "average_order_value", "$#,0.00", None),
)
# Metrics shown on cards of the Funnel and Products pages, with the change next to them.
CARD_ONLY_ROWS = (
    ("Drop after product view", "drop_after_product_view", "0.0%", 1),
    ("Drop after cart", "drop_after_cart", "0.0%", 1),
    ("Drop after checkout", "drop_after_checkout", "0.0%", 1),
    ("Cart abandonment", "cart_abandonment", "0.0%", 1),
    ("Product revenue", "product_revenue", "$#,0", None),
    ("Units sold", "units_sold", "#,0", None),
    ("Product page views", "product_views", "#,0", None),
)
CHANGE_ROWS = COMPARISON_ROWS + HEADLINE_ONLY_ROWS + CARD_ONLY_ROWS
# A fall in these metrics is good news.
LOWER_IS_BETTER = (
    "bounce_rate",
    "drop_after_product_view",
    "drop_after_cart",
    "drop_after_checkout",
    "cart_abandonment",
)
# DAX can only return a colour as text, so the colours are read from the report theme here.
THEME = (
    Path(__file__).resolve().parent.parent
    / "powerbi/ga_analytics.Report/StaticResources/RegisteredResources/web_analytics_theme.json"
)
_COLORS = json.loads(THEME.read_text(encoding="utf-8"))["dataColors"]
# Bars on the Acquisition page: the highest one, and the rest.
BAR_COLOR, TOP_BAR_COLOR = _COLORS[0], _COLORS[1]
# One purchase in two sessions is a rate of 50%, so sources with fewer sessions than this are left
# out when the conversion rate chart is drilled down.
MIN_SOURCE_SESSIONS = 100
ENOUGH_SESSIONS = (
    f"VAR enough = MIN({MIN_SOURCE_SESSIONS}, MAXX(ALLSELECTED(channels[traffic_source]), [sessions_count]))"
)
SAME_COLOR, BETTER_COLOR, WORSE_COLOR = _COLORS[2], _COLORS[8], _COLORS[9]
COMPARISON_COLUMNS = {
    "Previous month": "previous_month",
    "This month": "this_month",
    "Change": "change",
}
for _, _prefix, _format, _points in CHANGE_ROWS:
    MEASURE_FORMATS[f"{_prefix}_this_month"] = _format
    MEASURE_FORMATS[f"{_prefix}_previous_month"] = _format
    MEASURE_FORMATS[f"{_prefix}_change"] = "+0.00%;-0.00%;0.00%" if _points else "+0.0%;-0.0%;0.0%"

# Converter messages we know about and fix below. Anything else fails the build.
EXPECTED_WARNINGS = (
    "no home table recorded; the measure is placed on",  # measures land on the first table
    "[DatabaseQuery] no workspaceId/itemId given",  # placeholder source, replaced below
    "Power BI 'Fixed Decimal Number' keeps only 4 decimal places",  # gold stores money with 2
    "Power BI has no composite key",  # product_daily; a fact table needs no key in Power BI
)


def run_converter(yaml_path: Path) -> dict:
    """Run `ossie-microsoft export` and return the TMSL model.bim as a dict."""
    with tempfile.TemporaryDirectory() as tmp:
        bim, report = Path(tmp) / "model.bim", Path(tmp) / "report.json"
        exe = shutil.which("ossie-microsoft", path=str(Path(sys.executable).parent)) or "ossie-microsoft"
        result = subprocess.run(  # noqa: S603 (fixed arguments)
            [exe, "--quiet", "--report", str(report), "export", "-i", str(yaml_path), "-o", str(bim)],
            capture_output=True,
            text=True,
        )
        if not bim.exists():
            raise SystemExit(f"converter failed:\n{result.stdout}{result.stderr}")
        unexpected = [
            w
            for w in json.loads(report.read_text(encoding="utf-8"))["warnings"]
            if not any(known in w for known in EXPECTED_WARNINGS)
        ]
        if unexpected:
            raise SystemExit("converter reported something unexpected:\n  " + "\n  ".join(unexpected))
        return json.loads(bim.read_text(encoding="utf-8"))


def m_parameter(name: str, value: str) -> dict:
    """A Power Query text parameter, editable in Power BI (Edit parameters)."""
    return {
        "name": name,
        "kind": "m",
        "expression": f'"{value}" meta [IsParameterQuery=true, Type="Text", IsParameterQueryRequired=true]',
    }


def postgres_partition(name: str, table: str) -> dict:
    """Import-mode partition that fills the model table `name` from serving.<table>."""
    return {
        "name": name,
        "mode": "import",
        "source": {
            "type": "m",
            "expression": [
                "let",
                "    Source = PostgreSQL.Database(PostgresServer, PostgresDatabase),",
                f'    Data = Source{{[Schema="{SERVING_SCHEMA}", Item="{table}"]}}[Data]',
                "in",
                "    Data",
            ],
        },
    }


def source_tables(yaml_path: Path) -> dict[str, str]:
    """Dataset name -> its table in the serving schema, from `source: serving.<table>`."""
    model = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    return {d["name"]: d["source"].removeprefix(f"{SERVING_SCHEMA}.") for d in model["datasets"]}


def comparison_value(name: str, prefix: str, suffix: str, number_format: str) -> str:
    """DAX text of one cell, such as $119,400 or ▲ 5.0%. Empty when the metric is blank."""
    if suffix == "change":
        return f"[{name} vs month before]"  # the same text as under the headline number
    metric = f"[{prefix}_{suffix}]"
    return f'IF(ISBLANK({metric}), "", FORMAT({metric}, "{number_format}"))'


# DAX names of the two months. They follow the month filter in the report.
MONTH_NAMES = [
    "VAR last_day = CALCULATE(MAX(dates[date_day]), REMOVEFILTERS(dates[day_of_month]))",
    'VAR this_month = FORMAT(last_day, "mmmm yyyy")',
    'VAR month_before = FORMAT(EOMONTH(last_day, -1), "mmmm yyyy")',
]


def headline_change(prefix: str, points: int | None) -> list[str]:
    """DAX text under a headline number, such as "▲ 5.0%". Empty without a month before."""
    change = f"[{prefix}_change]"
    if points is None:
        size = f'FORMAT(ABS({change}), "0.0%")'
    else:
        size = f'FORMAT(ABS({change}) * 100, "0.{"0" * points}") & " pts"'
    return [
        f'VAR arrow = SWITCH(TRUE(), {change} > 0, "▲ ", {change} < 0, "▼ ", "")',
        f'RETURN IF(ISBLANK({change}), "", arrow & {size})',
    ]


def headline_color(prefix: str) -> list[str]:
    """DAX colour of the text under a headline number: one colour for better, one for worse."""
    change = f"[{prefix}_change]"
    up, down = (WORSE_COLOR, BETTER_COLOR) if prefix in LOWER_IS_BETTER else (BETTER_COLOR, WORSE_COLOR)
    return [f'SWITCH(TRUE(), {change} > 0, "{up}", {change} < 0, "{down}", "{SAME_COLOR}")']


def bar_color(top: str, detail: str, metric: str, shown: str = "") -> list[str]:
    """DAX for a bar chart with a drill down: orange for the highest bar of the level on screen.

    `shown` is the measure in the chart when it leaves out small sources. No bar means no colour:
    a colour alone would keep an empty row in the chart.
    """
    details, enough = f"ALLSELECTED({detail})", []
    if shown:
        enough = [ENOUGH_SESSIONS]
        details = f"FILTER({details}, [sessions_count] >= enough)"
    return [
        *enough,
        "VAR highest = IF(",
        f"    ISINSCOPE({detail}),",
        f"    MAXX({details}, [{metric}]),",
        f"    MAXX(ALLSELECTED({top}), [{metric}])",
        ")",
        f'VAR color = IF([{metric}] = highest, "{TOP_BAR_COLOR}", "{BAR_COLOR}")',
        f"RETURN IF(NOT ISBLANK([{shown or metric}]), color)",
    ]


def acquisition_measures() -> dict[str, tuple[str, list[str]]]:
    """Name -> (description, DAX) of the texts and bar colours on the Acquisition page."""
    channel, source = "channels[channel_grouping]", "channels[traffic_source]"

    def leader(metric: str) -> str:
        return f"MAXX(TOPN(1, VALUES({channel}), [{metric}]), {channel})"

    texts = {
        "Months shown": (
            "The months on the page: the month picked, or the first and last month loaded.",
            [
                'VAR first_month = FORMAT(MIN(dates[date_day]), "mmmm yyyy")',
                'VAR last_month = FORMAT(MAX(dates[date_day]), "mmmm yyyy")',
                'RETURN IF(first_month = last_month, first_month, first_month & " to " & last_month)',
            ],
        ),
        "Acquisition headline": (
            "Headline of the Acquisition page: the channel with the most sessions and with the most revenue.",
            [
                f"VAR by_sessions = {leader('sessions_count')}",
                f"VAR by_revenue = {leader('revenue')}",
                "RETURN SWITCH(",
                "    TRUE(),",
                '    ISBLANK([sessions_count]), "No sessions for these filters",',
                f'    HASONEVALUE({channel}), by_sessions & " only",',
                '    [revenue] = 0, by_sessions & " brings the most sessions, but no channel has revenue",',
                '    by_sessions = by_revenue, by_sessions & " brings the most sessions and revenue",',
                '    by_sessions & " brings the most sessions, " & by_revenue & " the most revenue"',
                ")",
            ],
        ),
    }
    for name, metric in (("Conversion rate shown", "conversion_rate"), ("Sessions shown", "sessions_count")):
        texts[name] = (
            f"The {metric} metric in the conversion rate chart. Empty for a source with fewer than"
            f" {MIN_SOURCE_SESSIONS} sessions, but never for the biggest source.",
            [
                ENOUGH_SESSIONS,
                f"RETURN IF(NOT (ISINSCOPE({source}) && [sessions_count] < enough), [{metric}])",
            ],
        )
    for metric in ("sessions_count", "revenue", "conversion_rate"):
        shown = "Conversion rate shown" if metric == "conversion_rate" else ""
        texts[f"Channel color {metric}"] = (
            f"Bar colour by channel, or by source after drilling down: orange for the highest {metric},"
            " teal for the rest.",
            bar_color(channel, source, metric, shown),
        )
    return texts


def funnel_measures() -> dict[str, tuple[str, list[str]]]:
    """Name -> (description, DAX) of the headline on the Funnel page."""
    return {
        "Funnel headline": (
            "Headline of the Funnel page: the step after which the largest share of sessions stops.",
            [
                "VAR after_view = [drop_after_product_view]",
                "VAR after_cart = [drop_after_cart]",
                "VAR after_checkout = [drop_after_checkout]",
                "VAR biggest = MAX(MAX(after_view, after_cart), after_checkout)",
                "RETURN SWITCH(",
                "    TRUE(),",
                '    ISBLANK(after_view), "No product views for these filters",',
                '    after_view = biggest, "The biggest drop is after the product view: "'
                ' & FORMAT(biggest, "0%") & " do not add to cart",',
                '    after_cart = biggest, "The biggest drop is after add to cart: "'
                ' & FORMAT(biggest, "0%") & " do not start checkout",',
                '    "The biggest drop is after checkout: " & FORMAT(biggest, "0%") & " do not buy"',
                ")",
            ],
        )
    }


def product_measures() -> dict[str, tuple[str, list[str]]]:
    """Name -> (description, DAX) of the headline, bar colour and unsold products on the Products page."""
    category, group = "products[product_category]", "products[product_group]"
    unsold = f'[product_views_count] > 0 && [units_sold_count] = 0 && SELECTEDVALUE({group}) <> "Unknown"'
    return {
        "Products headline": (
            "Headline of the Products page: the category with the most product revenue, and its share.",
            [
                f"VAR best = MAXX(TOPN(1, VALUES({category}), [product_revenue]), {category})",
                f"VAR best_revenue = MAXX(VALUES({category}), [product_revenue])",
                "RETURN SWITCH(",
                "    TRUE(),",
                '    ISBLANK([product_views_count]), "No products for these filters",',
                '    [product_revenue] = 0, "No product was sold",',
                f'    HASONEVALUE({category}), best & " only",',
                '    best & " earns the most: " & FORMAT(best_revenue / [product_revenue], "0%")'
                ' & " of product revenue"',
                ")",
            ],
        ),
        "Category color": (
            "Bar colour by category, or by product after drilling down: orange for the highest"
            " product revenue, teal for the rest.",
            bar_color(category, group, "product_revenue"),
        ),
        "Views without a sale": (
            "Product page views of one product, only if it was viewed and never bought in the months shown.",
            [f"IF({unsold}, [product_views_count])"],
        ),
        "Adds to cart without a sale": (
            "Adds to cart of one product, only if it was viewed and never bought in the months shown.",
            [f"IF({unsold}, [cart_adds_count])"],
        ),
        "Products without a sale": (
            "Number of products, all sizes and colour codes together, that were viewed and never bought.",
            [f"SUMX(VALUES({group}), IF({unsold}, 1, 0))"],
        ),
    }


def audience_measures() -> dict[str, tuple[str, list[str]]]:
    """Name -> (description, DAX) of the headline and bar colours on the Audience page."""
    device = "devices[device_category]"

    def device_by_rate(order: str) -> str:
        return f"MAXX(TOPN(1, used, [conversion_rate], {order}), {device})"

    texts = {
        "Audience headline": (
            "Headline of the Audience page: the device with the highest and with the lowest conversion rate.",
            [
                f"VAR used = FILTER(VALUES({device}), [sessions_count] > 0)",
                f"VAR best = {device_by_rate('DESC')}",
                f"VAR lowest = {device_by_rate('ASC')}",
                "VAR best_name = UPPER(LEFT(best, 1)) & MID(best, 2, 50)",
                "RETURN SWITCH(",
                "    TRUE(),",
                '    ISEMPTY(used), "No sessions for these filters",',
                '    [conversion_rate] = 0, "No session led to a purchase",',
                '    best = lowest, best_name & " only: " & FORMAT([conversion_rate], "0.00%")'
                ' & " of sessions buy",',
                '    best_name & " converts best: " & FORMAT(MAXX(used, [conversion_rate]), "0.00%")'
                ' & " of sessions buy, against " & FORMAT(MINX(used, [conversion_rate]), "0.00%")'
                ' & " on " & lowest',
                ")",
            ],
        ),
    }
    for metric in ("bounce_rate", "conversion_rate"):
        texts[f"Device color {metric}"] = (
            f"Bar colour by device: orange for the highest {metric}, teal for the rest.",
            [
                f"VAR highest = MAXX(ALLSELECTED({device}), [{metric}])",
                f'RETURN IF([{metric}] = highest, "{TOP_BAR_COLOR}", "{BAR_COLOR}")',
            ],
        )
    return texts


def text_measures() -> dict[str, tuple[str, list[str]]]:
    """Name -> (description, DAX) of the texts that name the two months on the page."""
    both = (
        "this_month & IF(ISBLANK([sessions_previous_month]), "
        '" (no data for " & month_before & ")", " vs " & month_before)'
    )
    texts = {
        "Comparison title": (
            "Title of the month comparison table: the two months, or the one missing.",
            [*MONTH_NAMES, f'RETURN "Month comparison: " & {both}'],
        ),
        "Header text": (
            "Header of the Overview page: the shop, and the month picked with the month before it."
            " With more months it names the first and the last one, because the cards add them up.",
            [
                *MONTH_NAMES,
                f"VAR months = IF(HASONEVALUE(dates[year_month]), {both}, [Months shown])",
                'RETURN "Google Merchandise Store  ·  " & months',
            ],
        ),
    }
    for word in ("sessions", "revenue"):
        texts[f"Daily {word} title"] = (
            f"Title of the daily {word} chart. Says which line is which month.",
            [
                *MONTH_NAMES,
                f'RETURN "Daily {word}: " & this_month & " (solid)" & '
                'IF(ISBLANK([sessions_previous_month]), "", " and " & month_before & " (dashed)")',
            ],
        )
    for name, prefix, _, points in CHANGE_ROWS:
        texts[f"{name} vs month before"] = (
            f"Text under the {name} headline number.",
            headline_change(prefix, points),
        )
        texts[f"{name} change color"] = (
            f"Colour of the text under the {name} headline number: better or worse.",
            headline_color(prefix),
        )
        # The other pages add up all months when none is picked. A change would not fit that total.
        texts[f"{name} change for one month"] = (
            f"The {name} change, only when one month is picked in the month filter.",
            [f'IF(HASONEVALUE(dates[year_month]), [{name} vs month before], "")'],
        )
    texts |= acquisition_measures() | funnel_measures() | product_measures() | audience_measures()
    return texts


def comparison_table() -> dict:
    """The `month_comparison` table: one row per metric, and the measures that fill its columns."""
    names = ["Month", *(name for name, *_ in COMPARISON_ROWS)]
    rows = ", ".join(f'{{"{name}", {i}}}' for i, name in enumerate(names))
    month_row = {"previous_month": "month_before", "this_month": "this_month", "change": '""'}
    measures = [
        {
            "name": column,
            "description": f"Text for the {column} column of the month comparison table.",
            "expression": [
                *MONTH_NAMES,
                "RETURN SWITCH(",
                f"    SELECTEDVALUE({COMPARISON_TABLE}[Metric]),",
                f'    "Month", {month_row[suffix]},',
                *[
                    f'    "{name}", {comparison_value(name, prefix, suffix, fmt)},'
                    for name, prefix, fmt, _ in COMPARISON_ROWS
                ],
                '    ""',
                ")",
            ],
        }
        for column, suffix in COMPARISON_COLUMNS.items()
    ]
    measures.append(
        {
            "name": "Change color",
            "description": "Colour of the Change column: better or worse, as under the headline numbers.",
            "expression": [
                "SWITCH(",
                f"    SELECTEDVALUE({COMPARISON_TABLE}[Metric]),",
                *[f'    "{name}", [{name} change color],' for name, *_ in COMPARISON_ROWS],
                f'    "{SAME_COLOR}"',
                ")",
            ],
        }
    )
    for name, (description, dax) in text_measures().items():
        number_format = {"formatString": MEASURE_FORMATS[name]} if name in MEASURE_FORMATS else {}
        measures.append({"name": name, "description": description, "expression": dax} | number_format)
    return {
        "name": COMPARISON_TABLE,
        "description": "Row names of the month comparison table. Layout only: no data, no formulas.",
        "columns": [
            {"name": "Metric", "dataType": "string", "sourceColumn": "Metric", "sortByColumn": "Position"},
            {
                "name": "Position",
                "dataType": "int64",
                "sourceColumn": "Position",
                "isHidden": True,
                "summarizeBy": "none",
            },
        ],
        "partitions": [
            {
                "name": COMPARISON_TABLE,
                "mode": "import",
                "source": {
                    "type": "m",
                    "expression": f"#table(type table [Metric = text, Position = Int64.Type], {{{rows}}})",
                },
            }
        ],
        "measures": measures,
    }


def post_process(bim: dict, sources: dict[str, str]) -> dict:
    model = bim["model"]

    # 1. Data source: PostgreSQL serving schema, Import mode.
    model["expressions"] = [
        m_parameter("PostgresServer", POSTGRES_SERVER),
        m_parameter("PostgresDatabase", POSTGRES_DATABASE),
    ]
    for table in model["tables"]:
        table["partitions"] = [postgres_partition(table["name"], sources[table["name"]])]

    # 2. Date table.
    tables = {t["name"]: t for t in model["tables"]}
    dates = tables[DATE_TABLE]
    dates["dataCategory"] = "Time"
    for column in dates["columns"]:
        if column["name"] == DATE_COLUMN:
            column["isKey"] = True
            column["dataType"] = "dateTime"
            column["formatString"] = "yyyy-mm-dd"
    # The month filter shows "Dec 2016". Text sorts by letter, so year_month keeps the months in date order.
    dates["columns"].append(
        {
            "type": "calculated",
            "name": "month_label",
            "description": "Month and year for the month filter, such as Dec 2016. Sorted by year_month.",
            "dataType": "string",
            "expression": 'FORMAT(dates[date_day], "mmm yyyy", "en-US")',
            "sortByColumn": "year_month",
            "summarizeBy": "none",
        }
    )

    # 3. Measures: format and folder.
    for table in model["tables"]:
        for measure in table.get("measures", []):
            in_comparison = measure["name"].endswith(("_month", "_change"))
            measure["displayFolder"] = COMPARISON_FOLDER if in_comparison else MEASURE_FOLDER
            if measure["name"] in MEASURE_FORMATS:
                measure["formatString"] = MEASURE_FORMATS[measure["name"]]

    # 4. Month comparison table.
    model["tables"].append(comparison_table())

    # Import mode is the only mode we use (guide v3, section 10).
    model.pop("defaultMode", None)
    return bim


def render(bim: dict) -> str:
    return json.dumps(bim, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--check", action="store_true", help="fail if model.bim differs from a fresh build")
    args = parser.parse_args()

    text = render(post_process(run_converter(OSSIE_MODEL), source_tables(OSSIE_MODEL)))
    if args.check:
        current = MODEL_BIM.read_text(encoding="utf-8") if MODEL_BIM.exists() else ""
        if current != text:
            print(f"{MODEL_BIM.relative_to(ROOT)} is out of date: run python -m semantic.build_powerbi")
            return 1
        print(f"{MODEL_BIM.relative_to(ROOT)} matches the Ossie model")
        return 0

    SEMANTIC_MODEL_DIR.mkdir(parents=True, exist_ok=True)
    MODEL_BIM.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {MODEL_BIM.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
