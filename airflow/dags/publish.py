"""publish: copy gold to PostgreSQL for Power BI (guide section 7).

Starts whenever the gold asset is updated, so after every transform run whose
gold tables and tests passed. Power BI reads the copies in the PostgreSQL
schema "serving".

    validate_ossie       is semantic/ga_analytics.ossie.yaml a valid Ossie file?
    check_gold_columns   does gold have every column that file lists?
    copy_to_serving      replace the serving tables with fresh copies of gold

If a check fails, nothing is copied and Power BI keeps the last good tables.

These runs have no logical date. Each run copies the whole of gold as it is
now, so running it twice gives the same tables. max_active_runs=1 makes the
runs wait in line instead of writing at the same time.

While this DAG is paused, Airflow does not remember gold updates. After
unpausing it, trigger it once by hand.
"""

from __future__ import annotations

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from lakehouse import DEFAULT_ARGS, GOLD, LAKEHOUSE_HOME, PYTHON

with DAG(
    dag_id="publish",
    description="Check the Ossie model, then copy gold to PostgreSQL for Power BI",
    schedule=[GOLD],
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["serving", "semantic"],
    doc_md=__doc__,
) as dag:
    validate_ossie = BashOperator(
        task_id="validate_ossie",
        cwd=LAKEHOUSE_HOME,
        bash_command=f"{PYTHON} -m semantic.validate_ossie",
        append_env=True,
    )

    check_gold_columns = BashOperator(
        task_id="check_gold_columns",
        cwd=LAKEHOUSE_HOME,
        bash_command=f"{PYTHON} -m semantic.publish_serving --check-only",
        append_env=True,
    )

    copy_to_serving = BashOperator(
        task_id="copy_to_serving",
        cwd=LAKEHOUSE_HOME,
        bash_command=f"{PYTHON} -m semantic.publish_serving",
        append_env=True,
    )

    validate_ossie >> check_gold_columns >> copy_to_serving
