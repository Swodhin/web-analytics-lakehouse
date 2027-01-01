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

## ADR-007: The bronze Iceberg table

**Decision.** One Iceberg table, `bronze.ga.ga_sessions` (catalog `bronze`,
namespace `ga`), written by `ingestion/bronze.py` with PyIceberg. It keeps the
source's column names and nesting, adds `_ingested_at`, `_source_table` and
`_batch_id`, and is partitioned by `month(date)`. A small `ga.load_audit`
table records each load's source and loaded row counts.

**Why.**
- *DATE, not text.* Iceberg's month transform only works on a date or
  timestamp, so `'20161101'` becomes `2016-11-01` before writing (guide
  section 4). Every other value stays exactly as received.
- *Month, not day, partitions.* One day of real GA data is a few MB. Day
  partitions would create hundreds of tiny files over four months; a month
  partition keeps files fewer and larger, and queries that filter on a date
  still skip the other months.
- *Overwrite by date, in one commit.* A load deletes that date's rows and
  appends the new ones in a single Iceberg snapshot. Running the same day
  twice leaves the same rows, and a reader never sees the day half-written.
- *Fail loudly on a count mismatch.* After writing, the loader counts the
  date's rows in the table and fails if they differ from the source (guide
  section 4, step 4). The loader also refuses a file containing rows for a
  different date, because it would otherwise touch dates it does not replace.

**Trade-off.** Replacing one day inside a month partition rewrites that
month's data file for the affected rows (copy-on-write). At this data size
that is milliseconds; at a much larger size we would partition by day.

## ADR-008: dbt reads Iceberg through DuckDB and writes silver to DuckLake

**Decision.** One dbt project (`dbt/`) with dbt-duckdb 1.12.0. Its profile
starts an in-memory DuckDB that attaches two catalogs:
`bronze` (Polaris, Iceberg REST, read-only) and `lake` (DuckLake, catalog in
the `ducklake` Postgres database, files in `s3://ducklake/`). Models are
written to `lake.silver`, later `lake.gold`.

**Why.**
- DuckDB's `iceberg` extension reads the bronze table straight from Polaris,
  so there is no copy step between bronze and silver.
- DuckDB keeps nothing itself (`:memory:`); everything durable is in Postgres
  and MinIO, so several Airflow tasks can use the lake (ADR-001).
- Polaris hands out no temporary S3 keys (MinIO has no STS, ADR-002), so the
  attach uses `ACCESS_DELEGATION_MODE none` and DuckDB reads the files with
  its own MinIO secret.

**Incremental silver, safe to rerun.** Every silver model (`slv_sessions`,
`slv_hits`, `slv_hit_products`) uses `delete+insert` on `session_date`,
through the shared `bronze_sessions` macro. Each run finds dates whose bronze rows were loaded after
the newest load already in silver, deletes those dates from silver and
inserts them again. This matches guide section 7: however many transform runs
fire, the result is the same. `dbt build --full-refresh` rebuilds from bronze.

**Unknown values.** NULL, empty text, `(not set)`,
`not available in demo dataset` and unfilled template text starting with `${`
(seen in product categories) become `Unknown`. IDs such as `transaction_id`
stay NULL instead. GA's own labels
`(none)`, `(direct)` and `(not provided)` mean something, so they stay.

**Trade-off.** `delete+insert` by date rewrites a whole day even if one row
changed. Days are small, and it is the simplest rule that is always correct.

## ADR-009: Ossie to Power BI through the Microsoft converter and a Postgres serving schema

**Decision.** `semantic/ga_analytics.ossie.yaml` is the only place tables,
joins and metrics are defined. `semantic/build_powerbi.py` runs the Apache
Ossie Microsoft converter (`ossie-microsoft export`) to produce a TMSL
`model.bim`, then post-processes it, and writes it into the Power BI project
`powerbi/ga_analytics.pbip`. Power BI imports the data from a `serving`
schema in the `ducklake` Postgres database, filled by
`semantic/publish_serving.py`.

**Pins.** Neither package is on PyPI, so both install from GitHub at a fixed
commit: the Ossie SDK at `apache/ossie@0d83b6d` (spec `0.3.0.dev0`) and the
converter at `apache/ossie-converters@59423f4`. The converter's own tests use
that same Ossie commit. The validator script and JSON schema are downloaded
from the same Ossie commit. Upgrade both together, on a branch, and rerun
the Power BI check.

**Why.**
- *Converter, not a hand-written model.* Power BI cannot read Ossie YAML. The
  converter is maintained by the Ossie project, with Microsoft maintainers.
- *TMSL `model.bim`, not TMDL.* The converter's Power BI project (TMDL) export
  needs Microsoft's .NET Tabular Object Model installed. `model.bim` needs
  nothing extra, and Power BI Desktop opens a project that stores its model
  this way.
- *Post-processing.* The converter can only bind tables to Snowflake or to a
  placeholder Fabric source, and puts every measure on the first table. The
  build rewrites each table to read `serving.<table>` from Postgres (Import
  mode, server and database as Power BI parameters), marks `dates` as the date
  table, and formats and groups measures. Any converter warning that the build
  does not expect stops it.
- *Postgres serving schema.* Power BI has no DuckLake connector but has a
  built-in PostgreSQL connector (guide v3, section 10). A schema inside the
  existing `ducklake` database needs no new database or role, so existing
  volumes keep working.
- *Every metric in SQL and DAX.* The SQL expression feeds the AI analyst and
  `publish_serving.py`, which prints each metric's value; the DAX expression
  is copied into Power BI. Until CI has a DAX engine, parity is checked by
  hand: the Power BI card must show the number the script printed.

**Result (2026-12-18).** Proven on Windows with one sample day:
`publish_serving.py` printed `sessions_count = 42`; Power BI Desktop opened
`powerbi/ga_analytics.pbip`, refreshed from Postgres (unencrypted connection
accepted) and a card showed 42. SQL and DAX agree.

**Result (2026-12-28).** Repeated on gold with all seven metrics for December
2016. The totals and the values for each of the 7 channels in Power BI Desktop
equal the SQL results.

**Result (2026-12-30), month comparison.** Purchases and the month-by-month
metrics were added to the Ossie model in SQL and DAX. With December split into
two pretend months, the DAX equals SQL on Postgres, with and without a device
filter.

**Result (2026-12-31), five report pages.** With December 2016 to March 2017 in
`serving`, the DAX behind every page equals SQL on Postgres, for all months together
and for each month. One known difference: Power BI stores the average order value with
4 decimals, so its change can differ in the last digit.

**Trade-offs and follow-ups.**
- A table visual cannot put measures on rows, so `build_powerbi.py` adds a small
  `month_comparison` table with the row names and formatted text. The metric
  formulas stay in the YAML, and a test checks that.
- The month comparison SQL always compares the two latest loaded months. The DAX
  also follows the month filter in the report.
- Week 1 published silver. Since 28 December 2026 the model lists seven gold
  tables, and `publish_serving.py` copies exactly the columns listed there.
- Power BI logs in as the `ducklake` owner. Before anything beyond a laptop,
  add a read-only role that can only read `serving`.
- Power BI Desktop rewrites `model.bim` when it saves. CI's drift check
  (`build_powerbi.py --check`) catches that. Run `build_powerbi.py` after every
  save: it restores `model.bim` and leaves the report pages alone.

## ADR-010: Airflow runs the pipeline from its own image, as commands

**Decision.** `airflow/Dockerfile` extends the official Airflow image with
the pipeline's packages (`requirements-pipeline.txt`: DuckDB, PyIceberg, dbt)
in a separate virtual environment, `/opt/lakehouse-venv`, and downloads
DuckDB's extensions at build time. `ingestion/`, `dbt/` and `semantic/` are mounted
read-only. DAG tasks are `BashOperator` commands such as
`python -m ingestion.bronze --date {{ ds }}` and `dbt build --select silver`.
Three DAGs:

- `ingest_ga`, daily over Nov 2016 to Mar 2017, catch-up off. One run loads
  one day, taken from the logical date. `load_bronze` uses the `bronze_writer`
  pool (1 slot) and updates the `bronze_ga_sessions` asset.
- `transform`, scheduled on that asset, `max_active_runs=1`. It has no
  logical date; dbt rebuilds whichever dates bronze has newer than silver.

**Why.** Installing dbt and PyIceberg into Airflow's own environment would
mix two sets of pinned packages that change on different schedules. A
separate environment keeps both stable, and the same commands work on a
laptop, in CI and in Airflow. Keeping the logic in `ingestion/` and dbt keeps
the DAG files thin (guide section 7). Building "every date not yet in silver"
follows the guide's backfill note: a backfill of 30 days fires 30 transform
runs, and each gives the same result.

**Trade-offs.** The image takes a few minutes to build the first time.
Settings inside containers use Docker service names (`minio`, `polaris`,
`postgres`), so `dbt/profiles.yml` now reads the hosts from `MINIO_HOST`,
`POLARIS_HOST` and `POSTGRES_HOST`, which default to `localhost`. `GA_SOURCE` picks where `ingest_ga` reads from. The default, `synthetic`, keeps
a clean clone and CI working without Google access. With `bigquery`,
`load_bronze` reads the day directly and there is no extract task. The
containers use the developer's own Google login file, mounted read-only. That
login expires, and `ingest_ga` then fails until someone signs in again, so
unattended runs would need a service account.
The failure callback only logs; alerts come later.

**Added 2026-12-31, the `publish` DAG.** Scheduled on the gold asset,
`max_active_runs=1`. Three tasks: validate the Ossie model, check its columns
against gold, copy to `serving`.
- *All tables change together.* The copy is one Postgres transaction with a row
  count check before the commit. A failed run leaves the last good tables.
- *Every run copies everything.* The tables are small (about 276,000 sessions),
  so there is no "what changed" logic. A backfill of 30 days
  starts 30 publish runs, and each gives the same result.
- *The Ossie validator is in the image.* It is downloaded when the image is
  built, so a run does not depend on GitHub.
- *Paused DAGs miss updates.* Airflow does not start a run later for an asset
  update that came while the DAG was paused. This is why `transform` did not
  start after February was loaded on 30 December: it was paused during the load.

## ADR-011: Gold is a star schema that loads by date, up to a set date

**Decision.** Gold has 8 dimensions, 4 facts and 3 daily summaries in
`lake.gold`, following the approved data model. The facts are incremental
(`delete+insert` on `session_date`, like silver). The dimensions and summaries
are rebuilt on every run. The variable `gold_end_date` in
`dbt/dbt_project.yml` is the last date gold is built for.

**Why.**
- *Facts compare loads date by date.* A fact rebuilds each date whose bronze
  load in silver is not the one it was built from (macro
  `gold_dates_to_build`). Comparing only with the newest load, as silver does,
  would miss days that were loaded earlier but let into gold later.
- *Dimensions are rebuilt.* They are small, and `dim_visitor` needs all of a
  visitor's dates to know the first and last one.
- *One place for each key.* Dimensions and facts make keys with the same macro
  (`dim_key`). `fct_hits` and `fct_transactions` take the visitor, channel,
  device and geography keys from `fct_sessions`, so they cannot disagree.
- *Unknown rows.* `dim_channel`, `dim_device`, `dim_geography`, `dim_page` and
  `dim_product` always have an Unknown row. Visitor IDs and dates are never
  missing (tested in silver), so those two have none.
- *Paid channels come from the channel grouping.* Most Paid Search visits in
  the data have the medium `(none)`, so the medium cannot tell. Paid means
  Paid Search, Display or Other Advertising. Affiliates are not counted as paid.
- *Size and colour are two columns.* The source has one text for both
  (`productVariant`), and only on checkout and purchase rows. `dim_product`
  splits it into `product_size` and `product_color`. The colours are a fixed
  list in the model, and a test on `product_size` fails if an unknown text
  appears. Then add it to the right list.
- *Products are grouped by name.* The shop records a view under one product
  code and a sale under the code of the size or colour, so views and sales are
  often on different codes. `product_group` is the tidied product name, without
  the product's own size or colour. The table still has one row per code.
- *One clean category per product.* The source has a clean category only on
  checkout and purchase rows; other rows have the menu path of the page, and one
  product appears under many menus. `product_category` is the category from the
  product's purchase rows, else from another code in its product group, else the
  main part of the menu path seen most often. The original paths stay in silver.
  The shop moved 11 products to another category in March 2017, such as journals
  from Office to Notebooks & Journals. The latest category counts for all of a
  product's sales, also the older ones, so each product stays in one category.
- *The same purchase twice in one order counts twice.* 39 orders in the source
  year have a purchase with the same items and amount more than once: 74 extra
  purchases, $4,568. Each time the customer added to the cart and went through
  checkout again in between, so they look like real second purchases. We cannot
  be fully sure, because they share one order ID. Google counts them too. When
  only the confirmation page is recorded again, that hit has no revenue, and
  `fct_transactions` leaves it out. 1 to 7 December has no such orders.
- *Two Airflow tasks.* Gold runs only if silver and its tests passed. The
  silver task uses `--indirect-selection buildable`, which leaves out tests that
  also read gold; they would fail while gold is still waiting for its turn.

**Trade-off.** Rebuilding dimensions reads all of silver up to the end date on
each run. That takes seconds now. If a reloaded day has no orders at all,
`fct_transactions` keeps that day's old rows, because dbt deletes only dates it
has new rows for. The test `assert_gold_facts_match_silver` then fails, and
`dbt build --select fct_transactions --full-refresh` fixes it.

## ADR-012: Weekly maintenance keeps 7 days of versions and checks every row

**Decision.** The `maintenance` DAG runs every Sunday. Bronze (Iceberg) and the
lake (DuckLake: silver and gold) each go through three steps in
`ingestion/maintenance.py`: merge small files, expire versions older than 7
days, delete unused files older than 3 days. The guide asks for these three
steps but gives no numbers; the numbers are a choice of this project.

**Why.**
- *7 days of versions.* Long enough to notice a bad load and read the table as it
  was before. Bronze can be loaded again from BigQuery, and silver and gold can
  be rebuilt from bronze, so older versions are not needed as a backup.
- *3 days before a file is deleted.* A running job writes its files first and adds
  them to the table last, so for a moment they look unused. Tasks are stopped
  after 30 minutes, so 3 days is far more than any job needs.
- *Every step compares all rows before and after.* A row count alone misses a
  changed value, so a checksum of the content is compared too. A difference
  fails the task, and the next step does not run.
- *Own code for Iceberg.* DuckLake has a built-in function for each step.
  PyIceberg 0.12 can only expire versions. Merging is an overwrite of one month
  with its own rows. Unused files are found by comparing the files in storage
  with every file the remaining versions use. If a file in use is not in the
  storage list, nothing is deleted.
- *One writer at a time.* The bronze tasks use the `bronze_writer` pool. The new
  `lake_writer` pool makes the lake tasks and `transform` take turns.

**Trade-offs.** DuckLake puts replaced files on a waiting list, so they are
deleted by the next weekly run, not by the run that replaced them. Between two
runs the lake therefore uses more space, not less. After a merge a bronze month is one
file, so loading one of its days again rewrites the whole month. A load started
by hand on the laptop does not use the Airflow pools; do not start one while
`maintenance` runs.

**Result (2027-01-01), first real run.** Six tasks in 75 seconds, all row checks
passed. Current data files: bronze sessions 121 to 4, load audit 128 to 1, silver
and gold 175 to 17. Expired versions: 83 in bronze, 102 in the lake, all from 21 to
24 December. Deleted files: 167 in bronze, 15 in the lake. Sessions (275,941),
transactions (3,889) and revenue ($539,908.50) are the same in gold and in `serving`.

## ADR-013: The AI analyst picks metrics, and code writes the SQL

**Decision.** The model is `openai/gpt-oss-120b` on Groq, an open-weight model.
Its name is a setting (`AGENT_MODEL`). It works through five MCP tools. For
normal questions it names a metric, filters and dates, and `agent/compiler.py`
builds the SQL from the Ossie formulas and joins.

**Why.**
- *Same numbers as Power BI.* No formula is in `agent/` or in the prompt. A test
  changes a metric in a copy of the Ossie file and sees the answer change.
- *Read-only is enforced by logins, not by the prompt.* `make agent-setup` creates
  a database login that can only read the DuckLake catalog, and a storage login
  that can only read files under `gold/`. DuckDB is also closed to other files,
  and its settings are locked.
- *No invented numbers.* Code compares every number and year in an answer with
  the tool results. A wrong one is sent back once. If it stays wrong, the rows
  are shown instead of the sentence. This check was added after the model wrote
  "March 2027" for March 2017.
- *A wrong name is an error, not a zero.* A filter value that is not in the data
  gives an error with the closest values.

**Trade-offs.** The number check does not catch a right number with a wrong
explanation, so the dates and the SQL can always be shown. The database login can
read the whole DuckLake catalog, so table names and small silver changes that
DuckLake keeps there are readable with it; the tools do not offer them. The free Groq limit measured on 2027-01-01 is 100
requests a day and 8,000 tokens a minute for each model. A question takes about
two requests, so about 50 questions a day.
