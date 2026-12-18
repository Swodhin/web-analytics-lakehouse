# Decision log

Short records of the choices that shape the project: what we chose, why, and
what we gave up. Newest at the bottom. Add one whenever you pick between two
reasonable options, so you can explain it later.

---

## ADR-001: One PostgreSQL server, three databases

**Decision.** A single Postgres container holds three databases, each with its
own login: `airflow` (Airflow metadata), `ducklake` (DuckLake catalog for
silver and gold) and `polaris` (Iceberg catalog metadata for bronze).

**Why.** Three Postgres containers would triple memory use on a laptop for no
benefit. Separate databases and logins still keep the tools apart: a bug or a
leaked password in one cannot read or drop another's tables. The guide asks for
Postgres as the DuckLake catalog so several tasks can connect at once (a local
DuckDB file only allows one writer).

**Trade-off.** One server is one point of failure. Fine for local development;
in production each would be a managed database with backups.

## ADR-002: Apache Polaris as the Iceberg REST catalog

**Decision.** Use Apache Polaris 1.9.1, storing its metadata in Postgres, for
the bronze Iceberg tables. The guide allows Lakekeeper or Polaris.

**Why.**
- Polaris is an Apache project and its images are on Docker Hub, so the image
  pulls work everywhere, including CI.
- It uses the same Postgres server, so there is nothing new to run or back up.
- A one-shot `polaris-bootstrap` job creates its tables and the root login, and
  `polaris-init` creates the `bronze` catalog. Both are safe to rerun.

**Details worth knowing.**
- MinIO has no AWS STS, so the catalog is created with `stsUnavailable: true`.
  Polaris does not hand out temporary credentials; every client (PyIceberg,
  DuckDB) uses its own S3 keys, and PyIceberg must send an empty
  `X-Iceberg-Access-Delegation` header.
- Only `endpointInternal` (`http://minio:9000`) is set on the catalog. If we
  also set `endpoint`, Polaris sends it to every client, and `minio` only
  resolves inside Docker, so laptop clients would fail.
- `drop-with-purge` is enabled so a dropped table's files are deleted too.

**Trade-off.** Polaris needs two setup jobs. Lakekeeper is a single container,
but its image is on quay.io, which was blocked where this was first built.

## ADR-003: MinIO image

**Decision.** `pgsty/minio:RELEASE.2026-08-04T00-00-00Z`, a pinned rebuild of
the MinIO community source, for local development only.

**Why.** The MinIO community repo was archived in April 2026 and official
images are no longer published (guide, section 2). This image is a maintained
rebuild of the open-source code with dated release tags, so we can pin one.

**To do.** Ask the mentor to approve this image, as the guide requires.

**Keeping it swappable.** Buckets are created with `aws-cli` (plain S3 API),
not MinIO's own `mc` tool, and every client talks plain S3 with path-style
URLs. Replacing MinIO with SeaweedFS or Garage should only change the
`minio` service.

## ADR-004: Airflow 3.4.1 with LocalExecutor

**Decision.** `apache/airflow:3.4.1-python3.12`, LocalExecutor, FAB login.

**Why.** The official compose file uses CeleryExecutor, which adds Redis and a
worker container. On one laptop, LocalExecutor runs tasks as processes of the
scheduler, which is enough for this project and uses far less memory.
Airflow 3 splits the old webserver into `api-server` (UI and REST API),
`scheduler`, `dag-processor` (parses DAG files) and `triggerer` (waits on
deferred tasks), so those are four containers.

**Trade-off.** LocalExecutor cannot spread tasks across machines. We limit
concurrent writers with an Airflow pool during backfills anyway.

## ADR-005: DuckDB pinned to 1.5.x

**Decision.** `duckdb==1.5.5` everywhere, with the matching DuckLake extension.

**Why.** Guide v3 asks for one 1.5.x release (1.5.2 or later) for the whole
project, with no move to 2.0. We saw why while building: a DuckLake catalog
first written by DuckDB 2.0 was refused by 1.5.5 ("catalog version is 1.1, but
the extension requires version 1.0"). Mixing versions can lock you out of
your own lakehouse, so every tool must use the same DuckDB.

## ADR-006: Synthetic data until BigQuery access

**Decision.** `ingestion/synthetic/generate_ga_sessions.py` writes daily
Parquet files with the same columns, types and nesting as the guide's BigQuery
query, for Nov 2016 to Feb 2017 (4 consecutive months, guide v3 section 4).

**Why.** It lets us build and test bronze, silver, gold and CI now. The data
deliberately contains the modelling traps from guide section 5.6 (midnight
sessions, micros, impressions, placeholders, NULLs), so tests catch them.

**Trade-off.** Numbers are fake. Reconciliation against BigQuery can only be
done once we have access; then only the extract step changes.

**Note.** Like the source, `date` is text (`'20161101'`). The bronze writer
converts it to a real DATE before writing, so Iceberg can partition by month.
