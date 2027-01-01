"""Builds the SQL for query_metric from the Ossie model.

The language model only picks names, filters and dates. This code writes the
SQL, from the formulas and the joins in the Ossie file. Each fact joins to its
dimensions many-to-one, so a join can never count a session twice.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from dataclasses import dataclass, field

from agent.ossie import Field, Metric, Ossie, QuestionError

COMPARISONS = {"=", "!=", ">", ">=", "<", "<="}
LISTS = {"in": "IN", "not in": "NOT IN"}


@dataclass
class Request:
    metrics: list[str]
    dimensions: list[str] = field(default_factory=list)
    filters: list[dict] = field(default_factory=list)  # {"field", "op", "value"}
    start_date: str | None = None
    end_date: str | None = None
    compare_start_date: str | None = None
    compare_end_date: str | None = None
    order_by: str | None = None
    descending: bool | None = None  # not given: numbers high to low, names and dates in order
    limit: int = 20


@dataclass
class Compiled:
    sql: str
    metrics: list[Metric]
    formats: dict[str, str]  # output column -> number format
    start: dt.date
    end: dt.date
    compare_start: dt.date | None
    compare_end: dt.date | None
    notes: list[str]


def quote(text: str) -> str:
    """A text value in SQL. Doubling the quote is all DuckDB needs."""
    return "'" + str(text).replace("'", "''") + "'"


def parse_date(text: str, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(str(text))
    except ValueError:
        raise QuestionError(f"{name} must look like 2017-03-31, not '{text}'") from None


def period(
    start: str | None, end: str | None, first: dt.date, last: dt.date, name: str, notes: list[str]
) -> tuple[dt.date, dt.date]:
    """Check a date range against the loaded data. Cut it to the loaded days, and say so."""
    a = parse_date(start, f"{name}start_date") if start else first
    b = parse_date(end, f"{name}end_date") if end else last
    if a > b:
        raise QuestionError(f"{name}start_date {a} is after {name}end_date {b}")
    if b < first or a > last:
        raise QuestionError(f"There is no data for {a} to {b}. Data is loaded for {first} to {last} only.")
    if a < first or b > last:
        notes.append(f"Only {max(a, first)} to {min(b, last)} is loaded, not all of {a} to {b}.")
    return max(a, first), min(b, last)


def literal(f: Field, value) -> str:
    """A filter value as SQL, checked against the type of the field."""
    try:
        if f.datatype == "Boolean":
            return {"true": "TRUE", "false": "FALSE"}[str(value).strip().lower()]
        if f.datatype in ("Integer", "Decimal"):
            return number(value)
        if f.datatype == "Date":
            return f"DATE {quote(dt.date.fromisoformat(str(value)).isoformat())}"
    except (KeyError, ValueError):
        raise QuestionError(f"'{value}' is not a {f.datatype} value for {f.name}") from None
    return quote(value)


def number(value) -> str:
    n = float(value)
    if not math.isfinite(n):
        raise ValueError(value)
    return repr(int(n)) if n.is_integer() else repr(n)


def condition(f: Field, op: str, value, find_value: Callable[[Field, str], str]) -> str:
    """One filter as SQL. find_value turns 'united states' into the spelling the data uses."""

    def one(v) -> str:
        return literal(f, find_value(f, str(v)) if f.datatype == "String" else v)

    if op == "contains":
        if f.datatype != "String" or not str(value).strip():
            raise QuestionError(f"'contains' needs a text field and a text value, not {f.name}")
        return f"contains(lower({f.sql}), lower({quote(value)}))"
    if op in LISTS or isinstance(value, list):
        values = value if isinstance(value, list) else [value]
        if not values or op not in {*LISTS, "=", "!="}:
            raise QuestionError(f"'{op}' on {f.name} cannot take the value {value}")
        keyword = "NOT IN" if op in ("not in", "!=") else "IN"
        return f"{f.sql} {keyword} ({', '.join(one(v) for v in values)})"
    if op not in COMPARISONS:
        raise QuestionError(f"Unknown operator '{op}'. Use {', '.join([*COMPARISONS, *LISTS, 'contains'])}")
    return f"{f.sql} {op} {one(value)}"


def compile_request(
    request: Request,
    ossie: Ossie,
    first: Callable[[str], tuple[dt.date, dt.date]],
    find_value: Callable[[Field, str], str],
    max_rows: int,
) -> Compiled:
    """first(dataset) gives the loaded date range of a dataset."""
    if not request.metrics:
        raise QuestionError("Give at least one metric")
    metrics = list({m.name: m for m in map(ossie.metric, request.metrics)}.values())
    facts = {m.dataset for m in metrics}
    if len(facts) > 1:
        raise QuestionError(
            "These metrics come from different datasets ("
            + ", ".join(f"{m.name}: {m.dataset}" for m in metrics)
            + "). Ask for them in separate calls."
        )
    (fact,) = facts
    dimensions = list({f.sql: f for f in map(ossie.dimension, request.dimensions)}.values())

    rows, groups = [], []  # filters on fields, and filters on metrics such as sessions_count >= 1000
    used = {f.dataset for f in dimensions}
    for item in request.filters:
        name, op, value = item.get("field", ""), str(item.get("op") or "(none)").lower(), item.get("value")
        wanted = next((m for m in metrics if name in (m.name, *m.synonyms)), None)
        if wanted is None and name in ossie.metrics:
            raise QuestionError(f"To filter on {name}, also list it under metrics")
        if wanted:
            # A total is almost never exactly one number, so "=" here is a mistake for ">=".
            if op not in COMPARISONS - {"=", "!="}:
                raise QuestionError(f"Filter {name} with >, >=, < or <=, not '{op}'")
            try:
                groups.append(f"{wanted.name} {op} {number(value)}")
            except (TypeError, ValueError):
                raise QuestionError(f"'{value}' is not a number for {name}") from None
            continue
        f = ossie.dimension(name)
        used.add(f.dataset)
        rows.append(condition(f, op, value, find_value))

    joins = []
    for name in sorted(used - {fact}):
        if (fact, name) not in ossie.joins:
            can = ", ".join([fact, *(to for source, to in ossie.joins if source == fact)])
            raise QuestionError(
                f"{metrics[0].name} cannot be split or filtered by {name}: the data does not link them. "
                f"It works with: {can}."
            )
        on = " AND ".join(f"{fact}.{a} = {name}.{b}" for a, b in ossie.joins[(fact, name)])
        joins.append(f"JOIN gold.{ossie.datasets[name].table} AS {name} ON {on}")

    notes: list[str] = []
    loaded = first(fact)
    start, end = period(request.start_date, request.end_date, *loaded, "", notes)
    compare = None
    if request.compare_start_date or request.compare_end_date:
        if not (request.compare_start_date and request.compare_end_date):
            raise QuestionError("Give both compare_start_date and compare_end_date")
        compare = period(request.compare_start_date, request.compare_end_date, *loaded, "compare_", notes)
        if (end - start) != (compare[1] - compare[0]):
            notes.append(
                f"The periods have different lengths: {(end - start).days + 1} days "
                f"and {(compare[1] - compare[0]).days + 1} days."
            )

    def select(a: dt.date, b: dt.date, indent: str = "") -> str:
        outputs = [f"{f.sql} AS {f.name}" for f in dimensions]
        outputs += [f"{m.sql} AS {m.name}" for m in metrics]
        where = [f"{ossie.date_field(fact).sql} BETWEEN DATE '{a}' AND DATE '{b}'", *rows]
        lines = [
            "SELECT " + ",\n       ".join(outputs),
            f"FROM gold.{ossie.datasets[fact].table} AS {fact}",
            *joins,
            "WHERE " + "\n  AND ".join(where),
        ]
        if dimensions:
            lines.append("GROUP BY " + ", ".join(f.sql for f in dimensions))
        return "\n".join(lines).replace("\n", "\n" + indent)

    formats = {m.name: m.format for m in metrics}
    names = [f.name for f in dimensions]
    if compare:
        outputs = [f"coalesce(now.{n}, before.{n}) AS {n}" for n in names]
        for m in metrics:
            outputs += [
                f"now.{m.name} AS {m.name}",
                f"before.{m.name} AS {m.name}_before",
                f"now.{m.name} - before.{m.name} AS {m.name}_change",
            ]
            formats[f"{m.name}_before"] = m.format
            formats[f"{m.name}_change"] = "points" if m.is_rate else m.format
            if not m.is_rate:
                outputs.append(
                    f"1.0 * (now.{m.name} - before.{m.name}) / nullif(before.{m.name}, 0) "
                    f"AS {m.name}_change_pct"
                )
                formats[f"{m.name}_change_pct"] = "+0.0%"
        on = " AND ".join(f"now.{n} = before.{n}" for n in names) or "TRUE"
        inner = (
            "WITH now AS (\n  "
            + select(start, end, "  ")
            + "\n), before AS (\n  "
            + select(*compare, "  ")
            + "\n)"
        )
        inner += "\nSELECT " + ",\n       ".join(outputs) + f"\nFROM now FULL JOIN before ON {on}"
        groups = [f"now.{g}" for g in groups]
        if groups:
            inner += "\nWHERE " + " AND ".join(groups)
    else:
        inner = select(start, end)
        if groups:
            inner += "\nHAVING " + " AND ".join(groups)

    outputs = [*names, *formats]
    order = request.order_by.strip().lower() if request.order_by else None
    if order and order not in outputs:
        try:
            order = ossie.metric(order).name
        except QuestionError:
            order = ossie.dimension(order).name
        if order not in outputs:
            raise QuestionError(f"order_by must be one of {', '.join(outputs)}")
    if names:
        over_time = dimensions[0].dataset == "dates"
        order = order or (names[0] if over_time else metrics[0].name)
        descending = order not in names if request.descending is None else request.descending
        # The names come last, so rows with the same value always come in the same order.
        last = [n for n in names if n != order]
        inner += f"\nORDER BY {order} {'DESC' if descending else 'ASC'} NULLS LAST"
        inner += "".join(f", {n}" for n in last)
    limit = max(1, min(int(request.limit), max_rows))
    # One row more than asked for, to know whether the list was cut.
    inner += f"\nLIMIT {limit + 1}" if names else ""
    return Compiled(inner, metrics, formats, start, end, *(compare or (None, None)), notes)
