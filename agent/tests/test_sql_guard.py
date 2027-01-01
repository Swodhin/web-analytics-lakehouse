"""Only one harmless SELECT on Ossie datasets gets through."""

import duckdb
import pytest

from agent.lake import close_doors
from agent.ossie import QuestionError
from agent.sql_guard import check


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT count(*) FROM sessions",
        "SELECT d.day_name, avg(s.pageviews) AS pages FROM sessions s JOIN dates d "
        "ON s.session_date = d.date_day GROUP BY 1 ORDER BY 2 DESC LIMIT 3",
        "WITH a AS (SELECT visitor_key, count(*) n FROM sessions GROUP BY 1) "
        "SELECT count(*) FROM a WHERE n > 1",
        "SELECT CASE WHEN hits > 5 THEN 'many' ELSE 'few' END AS g, "
        "sum(revenue_usd) FROM sessions GROUP BY 1",
        "SELECT date_trunc('month', session_date), round(avg(hits), 1) FROM sessions "
        "WHERE hits IS NOT NULL GROUP BY 1",
        "SELECT hits, row_number() OVER (ORDER BY hits DESC) FROM sessions",
        "SELECT hits FROM sessions UNION ALL SELECT units_sold FROM product_daily",
    ],
)
def test_normal_questions_pass_and_run(analyst, sql):
    assert analyst.run_readonly_sql(sql)["columns"]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM sessions",
        "DROP TABLE sessions",
        "UPDATE sessions SET hits = 0",
        "INSERT INTO sessions SELECT * FROM sessions",
        "CREATE TABLE x AS SELECT 1",
        "SELECT 1; DROP TABLE sessions",
        "ATTACH 'x.db'",
        "COPY sessions TO 'out.csv'",
        "COPY (SELECT 1) TO 's3://ducklake/x.csv'",
        "INSTALL httpfs",
        "LOAD httpfs",
        "SET memory_limit = '90GB'",
        "PRAGMA database_list",
        "CALL postgres_execute('lake', 'DROP TABLE x')",
        "SELECT * FROM read_csv('/etc/passwd')",
        "SELECT * FROM read_parquet('s3://bronze/*')",
        "SELECT * FROM read_text('.env')",
        "SELECT * FROM '.env'",
        "SELECT * FROM glob('*')",
        "SELECT * FROM postgres_query('lake', 'SELECT 1')",
        "SELECT * FROM duckdb_secrets()",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM gold.fct_sessions",
        "SELECT * FROM lake.silver.slv_sessions",
        "SELECT getenv('GROQ_API_KEY')",
        "SELECT current_setting('s3_secret_access_key')",
        "SELECT (SELECT count(*) FROM slv_hits) FROM sessions",
        "SELECT * FROM sessions, generate_series(1, 1000000000)",
        "SELECT * FROM sessions, LATERAL (SELECT 1)",
        "WITH RECURSIVE t AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM t) SELECT * FROM t",
        "WITH sessions AS (SELECT 1 AS hits) SELECT * FROM sessions",
        "not sql at all (",
        "",
    ],
)
def test_everything_else_is_refused(ossie, sql):
    with pytest.raises(QuestionError):
        check(sql, ossie)


def test_duckdb_itself_is_closed_too(tmp_path):
    """If the check above ever misses something, DuckDB still opens no file and no setting."""
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    con = duckdb.connect()
    close_doors(con, "s3://ducklake/gold/")
    for sql in (f"SELECT * FROM read_csv('{secret.as_posix()}')", "SET enable_external_access = true"):
        with pytest.raises(duckdb.Error):
            con.execute(sql)


def test_the_answer_is_labelled_as_not_governed(analyst):
    result = analyst.run_readonly_sql("SELECT count(*) AS visits FROM sessions WHERE revenue_usd > 20")
    assert result["rows"] == [["2"]]
    assert result["label"] == "not a governed metric"
