# Power BI project

`ga_analytics.pbip` is a Power BI Project: the report and its semantic model
saved as plain text files, so they live in Git like code.

| Path | What it is | Who writes it |
|---|---|---|
| `ga_analytics.SemanticModel/model.bim` | Tables, relationship and DAX measures | **Generated** from `semantic/ga_analytics.ossie.yaml` by `semantic/build_powerbi.py`. Never edit by hand. |
| `ga_analytics.SemanticModel/definition.pbism` | Says "this folder is a semantic model" | Written once by hand |
| `ga_analytics.Report/` | Report pages and visuals | By hand, in Power BI Desktop |
| `ga_analytics.pbip` | The file you double-click | Written once by hand |

To change a metric, change the Ossie YAML and regenerate. Do not change
measures or relationships in Power BI Desktop: the next build overwrites them,
and CI fails if `model.bim` does not match the YAML.

## How the data reaches Power BI

```
silver (DuckLake) --semantic/publish_serving.py--> Postgres "serving" schema --Import--> Power BI
Ossie YAML        --semantic/build_powerbi.py-----> model.bim (tables, join, measures) ---^
```

Power BI has no DuckLake connector, so the tables are copied into the
`serving` schema of the `ducklake` Postgres database, which Power BI reads
with its built-in PostgreSQL connector.

## Week-1 test: open the generated model in Power BI Desktop (Windows)

**Once:** install Power BI Desktop from the Microsoft Store. If your version
still has *File > Options and settings > Options > Preview features > Power BI
project (.pbip) save option*, turn it on and restart Desktop. Newer versions
have it on already.

**Each time** (PowerShell, in the repository folder):

```powershell
git pull
docker compose up -d --wait
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt     # first time only: adds the Ossie tools

# Only if silver is empty (for example after `docker compose down -v`):
.\.venv\Scripts\python.exe -m ingestion.synthetic.generate_ga_sessions --start 2016-11-01 --end 2016-11-02
.\.venv\Scripts\python.exe -m ingestion.bronze --date 2016-11-01
.\.venv\Scripts\python.exe -m ingestion.bronze --date 2016-11-02
# then the dbt build, as in the main README

# Copy silver into Postgres for Power BI, and print the metric values from the Ossie SQL:
.\.venv\Scripts\python.exe -m semantic.publish_serving

# Check the Ossie model and regenerate the Power BI model from it:
.\.venv\Scripts\python.exe -m semantic.validate_ossie
.\.venv\Scripts\python.exe -m semantic.build_powerbi
```

`publish_serving` ends with a line like `sessions_count = 85`. Note that number.

Then in Power BI Desktop:

1. *File > Open*, pick `powerbi\ga_analytics.pbip`.
2. Click **Refresh** (Home tab). When asked for credentials, choose
   **Database**, user `ducklake`, password = `DUCKLAKE_DB_PASSWORD` from your
   `.env`. If it says the server does not support encryption, click **OK**
   to connect without it (the database is on your own laptop).
3. On the empty *Overview* page, add a **Card** visual and drag
   `sessions_count` (folder *Metrics*, table *sessions*) onto it.
4. **It works if the card shows the same number `publish_serving` printed.**
   Drag `dates > year_month` into the card's filter or build a table with
   `year_month` and `sessions_count` to see it by month.
5. Close Desktop **without saving** for this test. Saving rewrites
   `model.bim` in Desktop's own format, and CI would then report drift. If you
   saved by accident: `git checkout -- powerbi`.

If the Postgres server or database is different on your machine, change it in
Desktop under *Transform data > Edit parameters* (`PostgresServer`,
`PostgresDatabase`), not in `model.bim`.
