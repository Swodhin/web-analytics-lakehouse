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
     and format the matching Ossie metric. They only lay out numbers: every
     formula stays in the YAML.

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
    "sessions_count": "#,0",
    "users": "#,0",
    "bounce_rate": "0.00%",
    "conversion_rate": "0.00%",
    "revenue": "$#,0.00",
    "average_order_value": "$#,0.00",
    "cart_abandonment": "0.00%",
    "purchases": "#,0",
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
COMPARISON_COLUMNS = {
    "Previous month": "previous_month",
    "This month": "this_month",
    "Change": "change",
}
for _, _prefix, _format, _points in COMPARISON_ROWS:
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


def comparison_value(prefix: str, suffix: str, number_format: str, points: int | None) -> str:
    """DAX text of one cell, such as $119,400, +5.0% or -0.04 pts. Empty when the metric is blank."""
    metric = f"[{prefix}_{suffix}]"
    if suffix != "change":
        text = f'FORMAT({metric}, "{number_format}")'
    elif points is None:
        text = f'FORMAT({metric}, "+0.0%;-0.0%;0.0%")'
    else:
        digits = "0." + "0" * points
        text = f'FORMAT({metric} * 100, "+{digits};-{digits};{digits}") & " pts"'
    return f'IF(ISBLANK({metric}), "", {text})'


def comparison_table() -> dict:
    """The `month_comparison` table: one row per metric, and the measures that fill its columns."""
    rows = ", ".join(f'{{"{name}", {i}}}' for i, (name, *_) in enumerate(COMPARISON_ROWS, start=1))
    measures = [
        {
            "name": column,
            "description": f"Text for the {column} column of the month comparison table.",
            "expression": [
                "SWITCH(",
                f"    SELECTEDVALUE({COMPARISON_TABLE}[Metric]),",
                *[
                    f'    "{name}", {comparison_value(prefix, suffix, fmt, points)},'
                    for name, prefix, fmt, points in COMPARISON_ROWS
                ],
                '    ""',
                ")",
            ],
        }
        for column, suffix in COMPARISON_COLUMNS.items()
    ]
    measures.append(
        {
            "name": "Comparison title",
            "description": "Title of the month comparison table: the two months, or the one missing.",
            "expression": [
                "VAR last_day = MAX(dates[date_day])",
                'VAR this_month = FORMAT(last_day, "mmmm yyyy")',
                'VAR month_before = FORMAT(EOMONTH(last_day, -1), "mmmm yyyy")',
                'RETURN "Month comparison: " & this_month & IF(ISBLANK([sessions_previous_month]), '
                '" (no data for " & month_before & ")", " vs " & month_before)',
            ],
        }
    )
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
