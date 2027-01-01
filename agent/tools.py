"""The five tools of the AI analyst, as an MCP server (guide v3, section 9).

MCP is a standard way to offer tools to a language model. The chat in
agent/chat.py uses this server, and any other MCP app can use the same one:

    python -m agent.tools        # serves the tools over stdin/stdout
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, Field

from agent import config, sql_guard
from agent.compiler import Request, compile_request, quote
from agent.lake import Lake, Result
from agent.ossie import Field as OssieField
from agent.ossie import Ossie, QuestionError

NOT_GOVERNED = "not a governed metric"


def show(value: Any, number_format: str = "") -> Any:
    """A value as the report shows it, using the Power BI format of the metric."""
    if value is None:
        return "no data"
    if isinstance(value, dt.date | bool | str) or not number_format:
        return (
            str(value)
            if isinstance(value, dt.date)
            else value
            if isinstance(value, bool | str)
            else plain(value)
        )
    n = float(value)
    if number_format == "points":
        return f"{n * 100:+.2f} points"
    sign = "+" if number_format.startswith("+") else ""
    decimals = len(number_format.partition(".")[2].rstrip("%"))
    if "%" in number_format:
        return f"{n * 100:{sign}.{decimals}f}%"
    if "$" in number_format:
        return f"{'-' if n < 0 else ''}${abs(n):,.{decimals}f}"
    return plain(value)


def plain(value: Any) -> str:
    n = float(value)
    return f"{int(n):,}" if n.is_integer() else f"{n:,.4f}".rstrip("0")


class Filter(BaseModel):
    field: str = Field(description="A field, or a metric in this call such as sessions_count")
    # Not given is an error with a clear text, never a silent "=": that once turned
    # "at least 1,000 sessions" into "exactly 1,000".
    op: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not in", "contains"] | None = Field(
        default=None, description="Always give it"
    )
    value: str | float | bool | list[str] = Field(description="For a yes/no field: true or false")


class Analyst:
    """Holds the Ossie model, the lake connection and the answers given so far."""

    def __init__(self, ossie: Ossie | None = None, lake: Lake | None = None):
        self.ossie = ossie or Ossie()
        self.lake = lake or Lake(self.ossie)
        self.results: list[dict] = []
        self._dates: dict[str, tuple[dt.date, dt.date]] = {}
        self._values: dict[str, dict[str, str]] = {}

    def loaded(self, dataset: str = "sessions") -> tuple[dt.date, dt.date]:
        if dataset not in self._dates:
            self._dates[dataset] = self.lake.loaded_dates(self.ossie, dataset)
        return self._dates[dataset]

    def find_value(self, f: OssieField, value: str) -> str:
        """The spelling the data uses. A wrong name gives an error with suggestions, never a silent 0."""
        if f.sql not in self._values:
            table = self.ossie.datasets[f.dataset].table
            rows = self.lake.run(f"SELECT DISTINCT {f.column} FROM gold.{table}", max_rows=100_000).rows
            self._values[f.sql] = {str(r[0]).lower(): str(r[0]) for r in rows if r[0] is not None}
        known = self._values[f.sql]
        if value.strip().lower() in known:
            return known[value.strip().lower()]
        table = self.ossie.datasets[f.dataset].table
        near = self.lake.run(
            f"SELECT {f.column} FROM gold.{table} GROUP BY 1 "
            f"ORDER BY contains(lower({f.column}), lower({quote(value)})) DESC, "
            f"jaro_winkler_similarity(lower({f.column}), lower({quote(value)})) DESC, 1 LIMIT 6"
        ).rows
        raise QuestionError(f"{f.name} has no value '{value}'. Closest: {', '.join(str(r[0]) for r in near)}")

    # ---- the tools ----

    def list_metrics(self, search: str = "") -> dict:
        words = search.lower().split()
        found = [
            {"name": m.name, "meaning": m.description, "synonyms": m.synonyms, "dataset": m.dataset}
            for m in self.ossie.governed_metrics()
            if all(w in " ".join([m.name, m.description, *m.synonyms]).lower() for w in words)
        ]
        return {"metrics": found or [m.name for m in self.ossie.governed_metrics()]}

    def describe_dataset(self, name: str) -> dict:
        d = self.ossie.datasets.get(name.strip().lower())
        if d is None:
            raise QuestionError(f"There is no dataset '{name}'. Datasets: {', '.join(self.ossie.datasets)}")
        return {
            "name": d.name,
            "meaning": d.description,
            "synonyms": d.synonyms,
            "fields": {
                f.name: f"{f.datatype}. {f.description}" + (" Key, only for joins." if f.hidden else "")
                for f in d.fields.values()
            },
            "joins": [
                f"{a}.{x} = {b}.{y}"
                for (a, b), keys in self.ossie.joins.items()
                for x, y in keys
                if d.name in (a, b)
            ],
        }

    def query_metric(self, request: Request) -> dict:
        c = compile_request(request, self.ossie, self.loaded, self.find_value, config.MAX_ROWS)
        result = self.lake.run(c.sql, max_rows=max(1, min(request.limit, config.MAX_ROWS)))
        return self.remember(
            result,
            sql=c.sql,
            formats=c.formats,
            governed=True,
            label="governed metric",
            metrics={m.name: m.description for m in c.metrics},
            datasets=sorted({c.metrics[0].dataset}),
            start_date=str(c.start),
            end_date=str(c.end),
            compare_start_date=c.compare_start and str(c.compare_start),
            compare_end_date=c.compare_end and str(c.compare_end),
            notes=c.notes,
            request=asdict(request),
        )

    def run_readonly_sql(self, sql: str) -> dict:
        checked = sql_guard.check(sql, self.ossie)
        first, last = self.loaded()
        return self.remember(
            self.lake.run(checked),
            sql=checked,
            formats={},
            governed=False,
            label=NOT_GOVERNED,
            metrics={},
            datasets=[d for d in self.ossie.datasets if f" {d}" in checked],
            start_date=str(first),
            end_date=str(last),
            compare_start_date=None,
            compare_end_date=None,
            notes=[f"Loaded dates are {first} to {last}. The SQL itself decides which of them it uses."],
            request={"sql": sql},
        )

    def explain_result(self, result_id: int | None = None) -> dict:
        if not self.results:
            raise QuestionError("There is no result to explain yet")
        number = result_id or len(self.results)
        if not 1 <= number <= len(self.results):
            raise QuestionError(f"There is no result {result_id}. Results: 1 to {len(self.results)}")
        r = self.results[number - 1]
        keys = ("result_id", "label", "sql", "datasets", "metrics", "start_date", "end_date", "notes")
        return {
            **{k: r[k] for k in keys},
            "data_loaded": "{} to {}".format(*self.loaded(r["datasets"][0] if r["governed"] else "sessions")),
            "gold_last_changed": self.last_change(),
            "ossie_version": self.ossie.version,
        }

    def last_change(self) -> str:
        """When DuckLake last wrote a new version of the lake (UTC)."""
        sql = "SELECT max(snapshot_time)::TIMESTAMPTZ AT TIME ZONE 'UTC' FROM ducklake_snapshots('lake')"
        try:
            return f"{self.lake.run(sql).rows[0][0]:%Y-%m-%d %H:%M} UTC"
        except QuestionError:
            return "unknown"

    def remember(self, result: Result, **details) -> dict:
        formats = details.pop("formats")
        record = {
            "result_id": len(self.results) + 1,
            **details,
            "columns": result.columns,
            "rows": [
                [show(v, formats.get(c, "")) for c, v in zip(result.columns, r, strict=True)]
                for r in result.rows
            ],
            "values": [
                [v if isinstance(v, bool | int | str | None) else str(v) for v in r] for r in result.rows
            ],
            "more_rows": result.more_rows,
            "milliseconds": result.milliseconds,
            "ossie_version": self.ossie.version,
        }
        self.results.append(record)
        return record


def for_model(record: dict) -> str:
    """The short version the language model reads. The SQL and the raw values stay out: they cost tokens."""
    lines = [f"result {record['result_id']} ({record['label']})"]
    if record["governed"]:
        dates = f"dates {record['start_date']} to {record['end_date']}"
        if record["compare_start_date"]:
            dates += f", compared with {record['compare_start_date']} to {record['compare_end_date']}"
        lines.append(dates)
        # A filter such as sessions_count >= 1000 is part of the answer, so its number may be named.
        lines += [f"only {f['field']} {f['op']} {f['value']}" for f in record["request"]["filters"]]
    lines += record["notes"]
    lines.append(" | ".join(record["columns"]))
    lines += [" | ".join(str(v) for v in row) for row in record["rows"]] or ["no rows"]
    if record["more_rows"]:
        lines.append("(there are more rows than shown)")
    return "\n".join(lines)


def build_server(analyst: Analyst) -> MCPServer:
    server = MCPServer("web-analytics-analyst", version=analyst.ossie.version)

    def reply(call, *args) -> CallToolResult:
        try:
            data = call(*args)
        except QuestionError as error:
            return CallToolResult(content=[TextContent(type="text", text=f"ERROR: {error}")], is_error=True)
        text = for_model(data) if "rows" in data else json.dumps(data, ensure_ascii=False)
        return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)

    @server.tool()
    def list_metrics(search: str = "") -> CallToolResult:
        """Definitions and synonyms of the metrics. Optional search words."""
        return reply(analyst.list_metrics, search)

    @server.tool()
    def describe_dataset(name: str) -> CallToolResult:
        """Fields of one dataset with their meaning, and its joins."""
        return reply(analyst.describe_dataset, name)

    @server.tool()
    def query_metric(
        metrics: list[str],
        dimensions: Annotated[list[str] | None, Field(description="Fields to split by")] = None,
        filters: list[Filter] | None = None,
        start_date: Annotated[
            str | None, Field(description="YYYY-MM-DD. Not given: all loaded dates")
        ] = None,
        end_date: str | None = None,
        compare_start_date: Annotated[
            str | None,
            Field(description="Earlier period to compare with. Returns before, change and change_pct"),
        ] = None,
        compare_end_date: str | None = None,
        order_by: Annotated[str | None, Field(description="An output column, such as revenue_change")] = None,
        descending: bool | None = None,
        limit: int = 20,
    ) -> CallToolResult:
        """Numbers for governed metrics. Use this for every question a metric can answer."""
        request = Request(
            metrics,
            dimensions or [],
            [f.model_dump() for f in filters or []],
            start_date,
            end_date,
            compare_start_date,
            compare_end_date,
            order_by,
            descending,
            limit,
        )
        return reply(analyst.query_metric, request)

    @server.tool()
    def run_readonly_sql(sql: str) -> CallToolResult:
        """Last resort: one DuckDB SELECT, only when no metric fits. Tables are the dataset names."""
        return reply(analyst.run_readonly_sql, sql)

    @server.tool()
    def explain_result(result_id: int | None = None) -> CallToolResult:
        """How a result was made: SQL, datasets, definitions, data freshness, Ossie version."""
        return reply(analyst.explain_result, result_id)

    return server


if __name__ == "__main__":
    build_server(Analyst()).run()
