"""Shared settings for the project's DAGs.

The DAG files stay thin (guide section 7): they only say WHAT runs and WHEN.
The work itself is done by tested Python code (ingestion/, semantic/) and by dbt,
run as commands with the pipeline's own Python environment, which the image
installs at /opt/lakehouse-venv (airflow/Dockerfile).

Airflow puts this plugins folder on the Python path, so DAGs can
`import lakehouse`.
"""

from __future__ import annotations

import logging
import os
from datetime import timedelta

from airflow.sdk import Asset

# Where the pipeline code and its Python environment live inside the containers.
LAKEHOUSE_HOME = "/opt/lakehouse"
PYTHON = "/opt/lakehouse-venv/bin/python"
DBT = "/opt/lakehouse-venv/bin/dbt"
DATA_DIR = f"{LAKEHOUSE_HOME}/data/synthetic"

# Where ingest_ga reads from: "synthetic" (default) or "bigquery". Set in .env.
GA_SOURCE = os.environ.get("GA_SOURCE", "synthetic")

# Assets: Airflow's "this table changed" signals. ingest_ga updates BRONZE
# after each day it loads, and that starts the transform DAG. transform updates
# GOLD, and that starts the publish DAG.
BRONZE = Asset(name="bronze_ga_sessions", uri="iceberg://bronze/ga/ga_sessions")
SILVER = Asset(name="silver_ga", uri="ducklake://lake/silver")
GOLD = Asset(name="gold_ga", uri="ducklake://lake/gold")

# Pool that lets only one task write to the bronze table at a time, so a
# backfill of many days does not run many Iceberg commits at once.
# docker-compose.yml (airflow-init) creates it.
BRONZE_POOL = "bronze_writer"

# The same for the DuckLake tables: transform and maintenance take turns.
LAKE_POOL = "lake_writer"

log = logging.getLogger(__name__)


def on_failure(context) -> None:
    """Called when a task fails for good (after its retries).

    For now it writes one clear line to the task log. Later this is the place
    to send an email or a chat message.
    """
    ti = context["task_instance"]
    log.error(
        "PIPELINE FAILURE: dag=%s task=%s run=%s try=%s",
        ti.dag_id,
        ti.task_id,
        ti.run_id,
        ti.try_number,
    )


DEFAULT_ARGS = {
    "owner": "data-eng",
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
    "execution_timeout": timedelta(minutes=30),
    "on_failure_callback": on_failure,
}
