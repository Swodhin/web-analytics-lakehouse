"""ingest_ga: load one day of GA sessions into bronze (guide section 7).

One DAG run = one day of data. The day is the run's logical date ({{ ds }}),
never "today", so any day can be loaded, reloaded or backfilled and always
gives the same rows.

    extract       write that day's source file. Runs only for the synthetic
                  sample; with GA_SOURCE=bigquery there is no extract task and
                  load_bronze reads BigQuery directly
    load_bronze   replace that date in the Iceberg table, count the rows,
                  write the counts to ga.load_audit and fail if they differ.
                  When it succeeds it updates the bronze asset, which starts
                  the transform DAG.

The schedule covers the sample months (Nov 2016 - Feb 2017). Catch-up is off:
load the months with a backfill (Airflow UI: Trigger > Backfill, or
`airflow backfill create --dag-id ingest_ga --from-date ... --to-date ...`).
"""

from __future__ import annotations

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from lakehouse import BRONZE, BRONZE_POOL, DATA_DIR, DEFAULT_ARGS, GA_SOURCE, LAKEHOUSE_HOME, PYTHON

with DAG(
    dag_id="ingest_ga",
    description="Load one day of GA sessions into the bronze Iceberg table",
    schedule="@daily",
    start_date=pendulum.datetime(2016, 11, 1, tz="UTC"),
    end_date=pendulum.datetime(2017, 2, 28, tz="UTC"),
    catchup=False,
    max_active_runs=4,
    default_args=DEFAULT_ARGS,
    tags=["bronze", "ingest"],
    doc_md=__doc__,
) as dag:
    load_bronze = BashOperator(
        task_id="load_bronze",
        cwd=LAKEHOUSE_HOME,
        bash_command=(
            f"{PYTHON} -m ingestion.bronze --date {{{{ ds }}}} --source {GA_SOURCE} --source-dir {DATA_DIR}"
        ),
        append_env=True,
        pool=BRONZE_POOL,
        outlets=[BRONZE],
    )

    if GA_SOURCE == "synthetic":
        extract = BashOperator(
            task_id="extract",
            cwd=LAKEHOUSE_HOME,
            bash_command=(
                f"{PYTHON} -m ingestion.synthetic.generate_ga_sessions"
                f" --start {{{{ ds }}}} --end {{{{ ds }}}} --out {DATA_DIR}"
            ),
            append_env=True,
        )

        extract >> load_bronze
