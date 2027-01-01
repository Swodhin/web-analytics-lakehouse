"""Checks SQL written by the language model before it runs (run_readonly_sql only).

It is an allow list: one SELECT, on datasets from the Ossie model, with known
harmless functions. Everything else is refused, so a new dangerous function in
a later DuckDB version is refused too. The database and storage logins are
read-only as well, so this is not the only lock.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from agent.ossie import Ossie, QuestionError

MAX_LENGTH = 4000
FUNCTIONS = {
    # totals
    "COUNT", "COUNT_IF", "SUM", "AVG", "MIN", "MAX", "MEDIAN", "STDDEV", "STDDEV_SAMP", "VARIANCE",
    "QUANTILE", "QUANTILE_CONT", "PERCENTILE_CONT", "ARG_MAX", "ARG_MIN", "CORR",
    # ranking
    "ROW_NUMBER", "RANK", "DENSE_RANK", "LAG", "LEAD", "FIRST_VALUE", "LAST_VALUE", "NTILE",
    # numbers and conditions
    "ABS", "ROUND", "CEIL", "FLOOR", "COALESCE", "NULLIF", "GREATEST", "LEAST", "CASE", "IF", "CAST",
    "TRY_CAST", "AND", "OR", "XOR",
    # text
    "LOWER", "UPPER", "TRIM", "LENGTH", "SUBSTRING", "CONCAT", "CONTAINS", "STARTS_WITH", "REPLACE",
    # dates
    "EXTRACT", "DATE_TRUNC", "TIMESTAMP_TRUNC", "DATE_DIFF", "DATE_ADD", "DATE_SUB", "YEAR", "MONTH",
    "DAY", "WEEK", "QUARTER", "DAYNAME", "MONTHNAME", "LAST_DAY",
}  # fmt: skip
STATEMENTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)
REFUSED = (
    exp.DML,
    exp.DDL,
    exp.Command,
    exp.Into,
    exp.Lock,
    exp.Lateral,
    exp.Unnest,
    exp.Parameter,
    exp.Placeholder,
)


def function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).upper()
    return node.sql_name()


def check(sql: str, ossie: Ossie) -> str:
    """Return the SQL to run, or raise QuestionError with the reason it is refused."""
    if len(sql) > MAX_LENGTH:
        raise QuestionError(f"The SQL is longer than {MAX_LENGTH} characters")
    try:
        statements = [s for s in sqlglot.parse(sql, read="duckdb") if s is not None]
    except SqlglotError as error:
        raise QuestionError(f"The SQL cannot be read: {str(error).splitlines()[0]}") from None
    if len(statements) != 1 or not isinstance(statements[0], STATEMENTS):
        raise QuestionError("Only a single SELECT is allowed. The analyst cannot change data.")
    tree = statements[0]

    for node in tree.walk():
        if isinstance(node, REFUSED) and not isinstance(node, STATEMENTS):
            raise QuestionError(f"{type(node).__name__.upper()} is not allowed. Only a plain SELECT is.")
        if isinstance(node, exp.With) and node.args.get("recursive"):
            raise QuestionError("WITH RECURSIVE is not allowed")
        if isinstance(node, exp.Func) and function_name(node) not in FUNCTIONS:
            raise QuestionError(f"The function {function_name(node)} is not allowed")

    names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    if names & set(ossie.datasets):
        raise QuestionError("Give the WITH parts other names than the datasets")
    for table in tree.find_all(exp.Table):
        # A table function, a file name or another schema never is a plain dataset name.
        plain = isinstance(table.this, exp.Identifier) and not table.args.get("db")
        if not plain or table.name.lower() not in names | set(ossie.datasets):
            raise QuestionError(
                f"'{table.sql(dialect='duckdb')}' is not an approved dataset. "
                f"Use: {', '.join(ossie.datasets)}"
            )
    # Run what was checked, not the text that came in.
    return tree.sql(dialect="duckdb", pretty=True)
