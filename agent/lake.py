"""The AI analyst's read-only connection to gold.

Three locks, and only the third one depends on this code:
  1. The database login may only read the DuckLake catalog.
  2. The storage login may only read files under gold/.
  3. DuckDB itself is closed: no other files, no network, no changed settings.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import duckdb

from agent import config
from agent.ossie import Ossie, QuestionError
from ingestion.settings import lake_connection


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple]
    more_rows: bool  # the row limit cut the result
    milliseconds: int


def create_views(con: duckdb.DuckDBPyConnection, ossie: Ossie) -> None:
    """One view per Ossie dataset, with only its listed columns. run_readonly_sql sees just these."""
    for d in ossie.datasets.values():
        columns = ", ".join(f"{f.column} AS {f.name}" for f in d.fields.values())
        con.execute(f"CREATE TEMP VIEW {d.name} AS SELECT {columns} FROM gold.{d.table}")


def close_doors(con: duckdb.DuckDBPyConnection, folder: str) -> None:
    """Allow files in one folder only, then lock the settings so no query can undo it."""
    con.execute(f"SET allowed_directories = ['{folder}']")
    con.execute("SET enable_external_access = false")
    con.execute("SET python_enable_replacements = false")
    con.execute("SET memory_limit = '2GB'")
    con.execute("SET lock_configuration = true")


class Lake:
    def __init__(self, ossie: Ossie, con: duckdb.DuckDBPyConnection | None = None):
        """Opens the real lake, unless a test hands in its own connection."""
        if con is None:
            env = config.reader_env()
            con = lake_connection(env)
            con.execute("USE lake")  # so gold.fct_sessions means lake.gold.fct_sessions
            create_views(con, ossie)
            close_doors(con, f"s3://{env.get('S3_BUCKET_DUCKLAKE', 'ducklake')}/gold/")
        self.con = con
        self.lock = threading.Lock()  # one query at a time on this connection

    def run(self, sql: str, max_rows: int = config.MAX_ROWS) -> Result:
        """Run one query. It is stopped after the time limit, and never returns more than max_rows."""
        with self.lock:
            timer = threading.Timer(config.QUERY_TIMEOUT_SECONDS, self.con.interrupt)
            start = time.perf_counter()
            timer.start()
            try:
                cursor = self.con.execute(sql)
                rows = cursor.fetchmany(max_rows + 1)
                columns = [c[0] for c in cursor.description]
            except duckdb.InterruptException:
                raise QuestionError(
                    f"The query was stopped after {config.QUERY_TIMEOUT_SECONDS} seconds. Ask for less."
                ) from None
            except duckdb.Error as error:
                raise QuestionError(f"The query failed: {str(error).splitlines()[0]}") from None
            finally:
                timer.cancel()
        took = round((time.perf_counter() - start) * 1000)
        return Result(columns, rows[:max_rows], len(rows) > max_rows, took)

    def loaded_dates(self, ossie: Ossie, dataset: str):
        """First and last date in gold for one dataset."""
        date = ossie.date_field(dataset)
        table = ossie.datasets[dataset].table
        first, last = self.run(f"SELECT min({date.column}), max({date.column}) FROM gold.{table}").rows[0]
        return first, last
