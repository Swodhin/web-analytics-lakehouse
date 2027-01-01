# Web Analytics Lakehouse + AI

Google Analytics sessions for the Google Merchandise Store, from raw data to
a governed lakehouse, a Power BI report and an AI analyst you can chat with.

> Status: **week 1.** The local stack, CI and a synthetic sample are in place,
> and the Iceberg -> DuckDB -> DuckLake path is proven with one day of data.
> The Ossie -> Power BI path is proven too: Power BI Desktop opens the generated
> model and shows the same Sessions number as the Ossie SQL (see [powerbi/](powerbi/README.md)).
> BigQuery ingestion starts once GCP access is available.

## Architecture

```
BigQuery GA sessions ──► BRONZE ──────────► SILVER ───────────► GOLD
(or synthetic sample)    Iceberg on MinIO   DuckLake on MinIO   DuckLake on MinIO
                         raw, nested        clean, flattened    star schema + marts
                         (Polaris catalog)  (catalog: Postgres) (catalog: Postgres)
                                                                    │
            Apache Ossie semantic model (YAML in Git) ──────────────┤
                                                                    ▼
                                                   Power BI   +   AI analyst
                         Apache Airflow orchestrates every step
```

## Stack (pinned versions)

| Layer | Tool | Version |
|---|---|---|
| Object storage | MinIO (`pgsty/minio`, see [ADR-003](docs/decisions.md)) | RELEASE.2026-08-04T00-00-00Z |
| Iceberg REST catalog | Apache Polaris | 1.9.1 |
| Catalog database | PostgreSQL | 17.12 |
| Orchestration | Apache Airflow | 3.4.1 (Python 3.12) |
| Compute | DuckDB (+ DuckLake extension) | 1.5.5 |
| Iceberg client | PyIceberg | 0.12.0 |
| Semantic model | Apache Ossie spec (`apache-ossie` SDK) | 0.3.0.dev0 @ `0d83b6d` |
| Ossie -> Power BI | `apache-ossie-microsoft` converter | 0.2.0.dev0 @ `59423f4` |
| Lint / tests | ruff / pytest | 0.17.8 / 9.2.0 |

## Quick start (clean clone)

You need Docker Desktop (or Docker Engine with Compose v2), Python 3.12+, and
about 4 GB of free RAM for Docker.

```bash
git clone https://github.com/Swodhin/web-analytics-lakehouse.git
cd web-analytics-lakehouse

make env        # creates .env from .env.example; change the passwords in it
make up         # docker compose up -d --wait  (about 1 minute the first time)
make install    # Python virtual environment with pinned tools
make smoke      # proves Airflow, Iceberg and DuckLake all work end to end
make sample     # writes the synthetic GA sample to data/synthetic/
```

No `make`? Use the commands directly: `cp .env.example .env`, then
`docker compose up -d --wait`, then `python scripts/smoke_test.py`.

### Windows users

The shell scripts in `docker/` run inside Linux containers, so they need
Linux (LF) line endings. `.gitattributes` makes Git check them out with LF
on every OS. If you cloned **before** that file existed and Postgres shows
`unhealthy` (its log says `/bin/sh^M: bad interpreter`), fix your copy once:

```powershell
git pull
git rm -r --cached -q .
git reset --hard          # re-checks out every file with LF endings
docker compose down -v    # Postgres only runs its setup on an empty volume
docker compose up -d --wait
```

In PowerShell use `Copy-Item .env.example .env` instead of `cp`. Keep
editors on LF for files in this repo (VS Code shows `LF`/`CRLF` in the
status bar).

| Service | URL | Login |
|---|---|---|
| Airflow UI | http://localhost:8080 | `AIRFLOW_ADMIN_USER` / `AIRFLOW_ADMIN_PASSWORD` from `.env` |
| MinIO console | http://localhost:9001 | `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` |
| Polaris (Iceberg REST) | http://localhost:8181/api/catalog | client `root` + `POLARIS_ROOT_CLIENT_SECRET` |
| PostgreSQL | localhost:5432 | databases `airflow`, `ducklake`, `polaris` |

`make down` stops everything and keeps data. `make reset` also deletes all
data volumes. `make help` lists every command.

### What `docker compose up` starts

| Service | Kind | What it does |
|---|---|---|
| `postgres` | long-running | One server, three databases with separate logins ([ADR-001](docs/decisions.md)) |
| `minio` | long-running | S3-compatible storage for all Iceberg and DuckLake files |
| `minio-init` | runs once | Creates the `bronze` and `ducklake` buckets with the plain S3 API |
| `polaris-bootstrap` | runs once | Creates Polaris's tables in Postgres and the root login |
| `polaris` | long-running | Iceberg REST catalog for the bronze layer |
| `polaris-init` | runs once | Creates the `bronze` Iceberg catalog on `s3://bronze` |
| `airflow-init` | runs once | Migrates the Airflow database, creates the admin user and the `bronze_writer` and `lake_writer` pools |
| `airflow-apiserver`, `-scheduler`, `-dag-processor`, `-triggerer` | long-running | Airflow 3, built from `airflow/Dockerfile` with the pipeline's packages ([ADR-010](docs/decisions.md)) |

Every "runs once" job is safe to run again: it notices the work is already
done and exits successfully.

## Synthetic data (until BigQuery access)

`make sample` writes one Parquet file per day, `ga_sessions_YYYYMMDD.parquet`,
for 1 Nov 2016 to 28 Feb 2017 (about 4,800 sessions, under 4 MB). The files
have the same columns and nesting as the guide's BigQuery query and include
the modelling traps from guide section 5.6 on purpose. See
[ADR-006](docs/decisions.md) and the docstring in
[`generate_ga_sessions.py`](ingestion/synthetic/generate_ga_sessions.py).

```bash
.venv/bin/python -m ingestion.synthetic.generate_ga_sessions --start 2016-11-01 --end 2016-11-07
```

## Bronze to silver (week-1 spike)

```bash
make sample              # synthetic daily files in data/synthetic/
make bronze DATE=2016-11-01   # one day -> Iceberg table bronze.ga.ga_sessions
make dbt-build           # bronze -> DuckLake silver and gold tables, plus tests
make spike               # all of the above, with reruns, as CI runs it
```

What happens, step by step:

1. **Bronze (Iceberg).** `ingestion/bronze.py` reads one day, turns the text
   `date` into a real DATE, adds `_ingested_at`, `_source_table` and
   `_batch_id`, and replaces that date in the table in one commit. The table
   is partitioned by month. It then counts the rows, writes the counts to
   `ga.load_audit` and fails if they differ from the source. Loading a day
   twice leaves the same rows.
2. **Silver (DuckLake).** dbt-duckdb attaches the Polaris catalog read-only
   and the DuckLake (catalog in Postgres, files in MinIO). Three silver tables
   flatten, type and clean the data, one nesting level at a time:
   * `slv_sessions`: one row per session per date
   * `slv_hits`: one row per hit (page view or event), keyed by session + hit number
   * `slv_hit_products`: one row per product per hit, with impression and click flags

   All three are incremental: each run rebuilds only the dates that changed in
   bronze, so reruns are safe. They share that logic in the
   `bronze_sessions` macro.
3. **Tests.** Unique and not-null keys, links between the tables (every hit
   has a session, every product has a hit), accepted codes, non-negative
   money, no placeholder text, no revenue on impressions, purchases match each session's total,
   and reconciliations that silver has the same sessions, revenue, hits and
   products as bronze for every date.

Why each choice was made: [ADR-007 and ADR-008](docs/decisions.md).

## Gold: the tables reports use

Gold is a star schema built from silver, in `dbt/models/gold/`. Every table and
column is described in the `.yml` file next to its model.

| Kind | Tables |
|---|---|
| 8 dimensions (what you filter by) | `dim_date`, `dim_visitor`, `dim_channel`, `dim_device`, `dim_geography`, `dim_page`, `dim_product`, `dim_ecommerce_action` |
| 4 facts (what happened) | `fct_sessions` (one visit), `fct_hits` (one hit), `fct_product_events` (one product in one hit), `fct_transactions` (one order) |
| 3 daily summaries | `agg_daily_channel`, `agg_funnel_daily`, `agg_product_daily` |

Total revenue always comes from `fct_sessions`. The facts load by date, and the
other tables are small and rebuilt on each run.

**Gold stops at a date.** `gold_end_date` in `dbt/dbt_project.yml` is the last
day gold is built for, now 31 March 2017. To add more days, move that date and
run gold again. It adds the missing days by itself.

To build only gold by hand, and to compare it with BigQuery (PowerShell):

```powershell
Get-Content .env | Where-Object { $_ -match '^[^#].*=' } | ForEach-Object { $n, $v = $_ -split '=', 2; Set-Item "env:$n" $v }
cd dbt; ..\.venv\Scripts\dbt.exe build --profiles-dir . --select gold; cd ..
.\.venv\Scripts\python.exe -m ingestion.validate_gold --start 2016-12-01 --end 2016-12-07
```

Why each choice was made: [ADR-011](docs/decisions.md).

## Airflow: run the pipeline day by day

Four DAGs, all paused when Airflow starts ([ADR-010](docs/decisions.md)):

| DAG | Starts | Does |
|---|---|---|
| `ingest_ga` | one run per day of data (Nov 2016 to Mar 2017) | `extract` writes that day's file, `load_bronze` replaces that date in bronze and checks the counts |
| `transform` | each time `ingest_ga` loads a day (the `bronze_ga_sessions` asset) | builds silver, then gold, and runs their tests. Silver builds every day bronze has that silver does not. Gold does the same from silver, up to `gold_end_date` |
| `publish` | each time `transform` builds gold (the `gold_ga` asset) | validates the Ossie model, checks that gold has every column it lists, then copies those tables to PostgreSQL (`serving`) for Power BI. If a check fails, the old tables stay |
| `maintenance` | every Sunday at 00:00 UTC | merges small files, expires versions older than 7 days, then deletes files no version uses. Every step checks that no row changed ([ADR-012](docs/decisions.md)) |

Try it with one week of the sample (PowerShell or any shell, from the repo folder):

```powershell
docker compose up -d --wait --build      # builds the Airflow image the first time (a few minutes)
docker compose exec airflow-scheduler airflow dags unpause ingest_ga
docker compose exec airflow-scheduler airflow dags unpause transform
docker compose exec airflow-scheduler airflow dags unpause publish
docker compose exec airflow-scheduler airflow backfill create --dag-id ingest_ga --from-date 2016-11-01 --to-date 2016-11-07
```

Then open http://localhost:8080. In `ingest_ga` each day turns green, one
`load_bronze` at a time. `transform` runs after them, and `publish` after each
`transform`. Then press Refresh in Power BI to see the new data. Running the same
backfill again changes nothing. In the UI you can do the same with the
toggles and **Trigger > Backfill**.

A paused DAG does not remember updates. If `transform` or `publish` was paused
while data was loaded, unpause it and trigger it once by hand.

### Weekly maintenance and time travel

Every load adds small files and a new version (snapshot) of the table. Old
versions stay readable, which is called time travel. `maintenance` keeps the last
7 days of versions and removes the rest. **Expired versions cannot be brought back.**

To see the versions, and what a run would remove, without changing anything (PowerShell):

```powershell
.\.venv\Scripts\python.exe -m ingestion.time_travel
.\.venv\Scripts\python.exe -m ingestion.maintenance expire bronze --dry-run
.\.venv\Scripts\python.exe -m ingestion.maintenance clean lake --dry-run
```

Proof that time travel works in both formats, saved before the first cleanup:
[docs/time-travel.md](docs/time-travel.md).

### Load real days from BigQuery

By default `ingest_ga` loads the synthetic sample. To load real data, sign in
with `gcloud auth application-default login` and set these in `.env`:

```
GCP_PROJECT=your-project-id
GA_SOURCE=bigquery
GOOGLE_LOGIN_FILE=C:/Users/you/AppData/Roaming/gcloud/application_default_credentials.json
```

Then recreate the containers and backfill:

```powershell
docker compose up -d --wait --build
docker compose exec airflow-scheduler airflow tasks list ingest_ga    # must list only load_bronze
docker compose exec airflow-scheduler airflow backfill create --dag-id ingest_ga --from-date 2016-12-01 --to-date 2016-12-07 --reprocess-behavior completed
```

Check the task list first: a run in synthetic mode replaces real rows for that
date with sample rows. If a run fails with `Reauthentication is needed`, sign
in again and run `docker compose up -d --wait --force-recreate`.

## Semantic layer and Power BI

All business definitions (tables, joins, metrics) live in one file,
`semantic/ga_analytics.ossie.yaml`. Power BI and, later, the AI analyst read
them from there, so "Sessions" means the same thing everywhere.

```bash
make ossie      # validate the YAML with the Apache Ossie validator
make powerbi    # regenerate powerbi/ga_analytics.SemanticModel/model.bim from it
make serving    # copy the gold tables in the model into Postgres (schema serving) and print each metric
```

How to open it in Power BI Desktop, with PowerShell commands:
[powerbi/README.md](powerbi/README.md). Why it is built this way:
[ADR-009](docs/decisions.md).

## How we work

- `main` is protected: every change goes through a pull request, and CI must pass.
- Short branches named `feat/...`, `fix/...`, `chore/...` or `docs/...`.
- Small commits whose messages say what changed and why.
- Never commit `.env`, keys or data files. `.gitignore` covers them, and CI
  scans the whole history with gitleaks.

### CI checks (on every pull request)

| Check | Status |
|---|---|
| Lint (ruff) | active |
| Unit tests (pytest) | active |
| Secret scan (gitleaks, full history) | active |
| Docker stack smoke test (clean clone, `compose up`, `smoke_test.py`) | active |
| dbt build of silver and gold on a small fixture (`scripts/e2e_bronze_silver.sh`, in the Docker job) | active |
| Ossie validation, converter run and drift check (`semantic` job) | active |
| SQL and DAX parity | by hand in Power BI Desktop for now (CI has no DAX engine) |

## Repository layout

```
docker-compose.yml        the whole local stack
.env.example              settings template (copy to .env)
Makefile                  shortcuts: make help
docker/                   init scripts for Postgres and Polaris
airflow/                  Airflow image (Dockerfile), DAGs (thin) and shared DAG settings (plugins/lakehouse.py)
requirements-pipeline.txt packages the pipeline runs with (laptop, CI and the Airflow image)
ingestion/                source -> bronze code (bronze.py), and the synthetic generator
dbt/                      dbt project: silver and gold models in DuckLake, with tests
scripts/smoke_test.py     end-to-end check of the stack
scripts/e2e_bronze_silver.sh  week-1 spike: sample -> bronze -> silver -> serving, with reruns
semantic/                 Ossie model (the only place metrics are defined) and its build scripts
powerbi/                  Power BI project; its semantic model is generated from semantic/
docs/decisions.md         decision log (why we chose what we chose)
docs/time-travel.md       proof that old versions of the tables can be read
.github/workflows/ci.yml  CI
```

Coming next: `agent/`, `web/`.

## Corrections to AI-assisted suggestions

The guide asks us to record where AI-generated suggestions needed fixing.

| Area | First suggestion | What was wrong | Fix |
|---|---|---|---|
| Polaris bootstrap | Run the admin tool against an empty `polaris` database | Polaris expects the `polaris_schema` schema to exist and failed with "no schema has been selected" | The Postgres init script creates it |
| Polaris catalog | Set both `endpoint` and `endpointInternal` to `http://minio:9000` | Polaris passes `endpoint` to clients; `minio` does not resolve on the laptop | Set only `endpointInternal` |
| PyIceberg | Default settings | PyIceberg asks for vended credentials, which MinIO (no STS) cannot give | Send an empty `X-Iceberg-Access-Delegation` header and use our own S3 keys |
| DuckDB | Latest DuckDB (2.0) | Guide v3 requires 1.5.x, and a catalog created by 2.0 is refused by 1.5 | Pin `duckdb==1.5.5` everywhere |
| Synthetic data | Copy midnight-crossing sessions whole to the next day | Revenue would be counted twice | Split hits and totals at midnight |
| Bronze write | Install `pyiceberg[s3fs,pyarrow]` only | Writing a table partitioned by `month(date)` needs the `pyiceberg-core` extra ("pyiceberg_core needs to be installed") | Add the extra and pin `pyiceberg-core==0.10.1` |

## AI analyst: ask the data in the terminal

`agent/` answers questions about the gold tables in plain words. The language
model only picks a metric, filters and dates. Code builds the SQL from the Ossie
model, so an answer uses the same definitions as the Power BI report.

| File | Does |
|---|---|
| `ossie.py` | reads metrics, fields, joins and synonyms from the Ossie file |
| `compiler.py` | turns a metric, filters and dates into SQL |
| `lake.py` | the read-only connection to gold, with a row limit and a time limit |
| `sql_guard.py` | checks SQL the model writes itself: one SELECT, approved datasets and functions only |
| `tools.py` | the five MCP tools: `list_metrics`, `describe_dataset`, `query_metric`, `run_readonly_sql`, `explain_result` |
| `chat.py` | the conversation, and the check that every number comes from a tool |

Set up once: put `GROQ_API_KEY` and the `AGENT_*` values from `.env.example` in
`.env`, then run `make agent-setup`. Start it with `make chat`, or in PowerShell:

```powershell
.\.venv\Scripts\pip.exe install -r requirements-agent.txt
.\.venv\Scripts\python.exe -m agent.chat
```

Type `sql` to see the last query and `exit` to stop. Every question is logged in
`agent/logs/` (not in Git). Questions and query results go to Groq. Why each
choice was made: [ADR-013](docs/decisions.md).
