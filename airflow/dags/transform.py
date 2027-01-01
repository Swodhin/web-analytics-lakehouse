"""transform: build the dbt silver and gold models (guide section 7).

Starts whenever the bronze asset is updated, so after every day ingest_ga
loads. These runs have no logical date, so the dbt models decide what to do
themselves: each build rebuilds every date that bronze holds and silver does
not have yet (or that bronze reloaded). That is why a backfill that starts
this DAG 30 times still gives the same tables as one run (the guide's
backfill note). max_active_runs=1 makes the runs wait in line instead of
writing at the same time.

    dbt_build_silver   dbt build --select silver   (models + their tests)
    dbt_build_gold     dbt build --select gold     (only if silver passed)

Gold stops at the date gold_end_date in dbt/dbt_project.yml, even when silver
holds more days.
"""

from __future__ import annotations

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from lakehouse import BRONZE, DBT, DEFAULT_ARGS, GOLD, LAKE_POOL, LAKEHOUSE_HOME, SILVER

with DAG(
    dag_id="transform",
    description="dbt build silver, then gold, whenever bronze changes",
    schedule=[BRONZE],
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["silver", "gold", "dbt"],
    doc_md=__doc__,
) as dag:
    # "buildable" leaves out tests that also need gold (for example "gold matches
    # silver"). Gold is not rebuilt yet at this point, so they would fail.
    dbt_build_silver = BashOperator(
        task_id="dbt_build_silver",
        cwd=f"{LAKEHOUSE_HOME}/dbt",
        bash_command=f"{DBT} build --profiles-dir . --select silver --indirect-selection buildable",
        append_env=True,
        pool=LAKE_POOL,
        outlets=[SILVER],
    )

    dbt_build_gold = BashOperator(
        task_id="dbt_build_gold",
        cwd=f"{LAKEHOUSE_HOME}/dbt",
        bash_command=f"{DBT} build --profiles-dir . --select gold",
        append_env=True,
        pool=LAKE_POOL,
        outlets=[GOLD],
    )

    dbt_build_silver >> dbt_build_gold
