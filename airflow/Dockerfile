# The Airflow image for this project: the official image plus the pipeline's
# own Python packages (requirements-pipeline.txt).
#
# Those packages go into a separate virtual environment, /opt/lakehouse-venv,
# so they can never break Airflow's own pinned packages. DAG tasks run the
# pipeline as commands with that environment's python and dbt.
#
# Built by `docker compose up` (see x-airflow-common in docker-compose.yml).
FROM apache/airflow:3.4.1-python3.12

USER root
RUN mkdir -p /opt/lakehouse-venv /opt/lakehouse/data \
 && chown -R airflow:0 /opt/lakehouse-venv /opt/lakehouse \
 && chmod -R g+rwX /opt/lakehouse
USER airflow

COPY --chown=airflow:0 requirements-pipeline.txt /tmp/requirements-pipeline.txt
RUN python -m venv /opt/lakehouse-venv \
 && /opt/lakehouse-venv/bin/pip install --no-cache-dir -r /tmp/requirements-pipeline.txt

# Download DuckDB's extensions now, so dbt does not fetch them on every run.
# They go to $HOME/.duckdb; group 0 can read them whatever AIRFLOW_UID is.
RUN /opt/lakehouse-venv/bin/python -c "import duckdb; c = duckdb.connect(); [c.install_extension(e) for e in ('httpfs', 'iceberg', 'ducklake', 'postgres', 'avro')]" \
 && chmod -R g+rX /home/airflow/.duckdb

# Download the Apache Ossie validator now, so the publish DAG does not need GitHub.
# It goes to /opt/lakehouse/.ossie. docker-compose.yml mounts the live code over
# the two folders copied here.
COPY --chown=airflow:0 ingestion/__init__.py ingestion/settings.py /opt/lakehouse/ingestion/
COPY --chown=airflow:0 semantic/__init__.py semantic/validate_ossie.py /opt/lakehouse/semantic/
RUN cd /opt/lakehouse && /opt/lakehouse-venv/bin/python -m semantic.validate_ossie --download-only \
 && chmod -R g+rwX /opt/lakehouse/.ossie
