"""maintenance: weekly cleanup of the lakehouse (guide section 7).

Runs every Sunday at 00:00 UTC. Bronze (Iceberg) and lake (DuckLake: silver and
gold) go through the same three steps:

    merge     join many small files into fewer big ones. Rows do not change
    expire    forget versions older than 7 days. The current version always stays
    clean     delete files that no remaining version uses, after a wait of 3 days

Every task compares the rows of all tables before and after (count and
checksum). If anything differs it fails, and the next step does not run.

Ages are counted from the time of the run, not from "now", so a retry removes
the same things. Each task holds the pool of its layer, so it never runs at the
same time as an ingest_ga load or a transform build.

Expired versions cannot be brought back. To see what a run would remove, without
removing it:

    python -m ingestion.maintenance clean bronze --dry-run

This DAG updates no asset, because the rows stay the same. It does not start
transform or publish.
"""

from __future__ import annotations

import pendulum
from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG
from lakehouse import BRONZE_POOL, DEFAULT_ARGS, LAKE_POOL, LAKEHOUSE_HOME, PYTHON

with DAG(
    dag_id="maintenance",
    description="Merge small files, expire old versions and delete unused files, every week",
    schedule="@weekly",
    start_date=pendulum.datetime(2027, 1, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["bronze", "silver", "gold", "maintenance"],
    doc_md=__doc__,
) as dag:
    for layer, pool in (("bronze", BRONZE_POOL), ("lake", LAKE_POOL)):
        merge, expire, clean = (
            BashOperator(
                task_id=f"{step}_{layer}",
                cwd=LAKEHOUSE_HOME,
                bash_command=(
                    f"{PYTHON} -m ingestion.maintenance {step} {layer}"
                    " --as-of {{ dag_run.run_after.isoformat() }}"
                ),
                append_env=True,
                pool=pool,
            )
            for step in ("merge", "expire", "clean")
        )
        merge >> expire >> clean
