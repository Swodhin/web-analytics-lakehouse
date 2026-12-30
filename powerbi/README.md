# Power BI project

`ga_analytics.pbip` is a Power BI Project: the report and its semantic model
saved as plain text files, so they live in Git like code.

| Path | What it is | Who writes it |
|---|---|---|
| `ga_analytics.SemanticModel/model.bim` | Tables, relationship and DAX measures | **Generated** from `semantic/ga_analytics.ossie.yaml` by `semantic/build_powerbi.py`. Never edit by hand. |
| `ga_analytics.SemanticModel/definition.pbism` | Says "this folder is a semantic model" | Written once by hand |
| `ga_analytics.Report/` | Report pages and visuals | Power BI Desktop, or by editing the JSON files |
| `ga_analytics.pbip` | The file you double-click | Written once by hand |

To change a metric, change the Ossie YAML and regenerate. Do not change
measures or relationships in Power BI Desktop: the next build overwrites them,
and CI fails if `model.bim` does not match the YAML.

## How the data reaches Power BI

```
gold (DuckLake)   --semantic/publish_serving.py--> Postgres "serving" schema --Import--> Power BI
Ossie YAML        --semantic/build_powerbi.py-----> model.bim (tables, join, measures) ---^
```

Power BI has no DuckLake connector, so the tables are copied into the
`serving` schema of the `ducklake` Postgres database, which Power BI reads
with its built-in PostgreSQL connector.

## Test: open the generated model in Power BI Desktop (Windows)

**Once:** install Power BI Desktop from the Microsoft Store. If your version
still has *File > Options and settings > Options > Preview features > Power BI
project (.pbip) save option*, turn it on and restart Desktop. Newer versions
have it on already.

**Each time** (PowerShell, in the repository folder):

```powershell
git pull
docker compose up -d --wait
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt     # first time only: adds the Ossie tools

# Only if gold is empty (for example after `docker compose down -v`):
.\.venv\Scripts\python.exe -m ingestion.synthetic.generate_ga_sessions --start 2016-11-01 --end 2016-11-02
.\.venv\Scripts\python.exe -m ingestion.bronze --date 2016-11-01
.\.venv\Scripts\python.exe -m ingestion.bronze --date 2016-11-02
# then the dbt build, as in the main README

# Copy gold into Postgres for Power BI, and print the metric values from the Ossie SQL:
.\.venv\Scripts\python.exe -m semantic.publish_serving

# Check the Ossie model and regenerate the Power BI model from it:
.\.venv\Scripts\python.exe -m semantic.validate_ossie
.\.venv\Scripts\python.exe -m semantic.build_powerbi
```

`publish_serving` ends with one line per metric, such as `sessions_count = 79124`.
Note those numbers.

Then in Power BI Desktop:

1. *File > Open*, pick `powerbi\ga_analytics.pbip`.
2. Click **Refresh** (Home tab). When asked for credentials, choose
   **Database**, user `ducklake`, password = `DUCKLAKE_DB_PASSWORD` from your
   `.env`. If it says the server does not support encryption, click **OK**
   to connect without it (the database is on your own laptop).
3. On the empty *Overview* page, add a **Table** visual and tick every metric
   (folder *Metrics*, table *sessions*).
4. **It works if the table shows the same numbers `publish_serving` printed.**
   Tick `channels > channel_grouping` too, to test a join.
5. Close Desktop without saving when nothing in the report was changed.

## Change a report page and save it

Saving in Desktop writes two things: the report pages, which belong in Git,
and `model.bim` in Desktop's own format, which does not. Regenerating
`model.bim` after every save keeps the pages and brings the model back:

1. Change the page in Desktop, save, and close Desktop.
2. Regenerate the model:

   ```powershell
   .\.venv\Scripts\python.exe -m semantic.build_powerbi
   ```

3. Run `git status`. The changes must be in `powerbi/ga_analytics.Report/`, and
   `model.bim` must not be listed. Commit the report files.

A measure or relationship made in Desktop is lost in step 2. Add it to
`semantic/ga_analytics.ossie.yaml` instead.

## Report pages

| Page | Contents | Status |
|---|---|---|
| Overview | Sessions, users, revenue, conversion rate, average order value and bounce rate; sessions and revenue per day; month comparison table; filters for month, device, country and channel | Built |
| Metric check | All seven metrics by channel, to compare with `publish_serving` | Built |
| Acquisition, Funnel, Products, Audience | Guide v3, section 10 | Not built yet |

The month comparison table shows the month picked in the filter and the month
before it, or the two latest months when no month is picked. Counts and money
change in percent, rates in points (pts). *Previous month* and *Change* are empty
when the month before is not loaded. *Purchases* is Google's count of
transactions, the same count average order value divides by. The metrics are in
the Ossie model; the `month_comparison` table in `model.bim` only holds the row
names and the text formats, and is written by `semantic/build_powerbi.py`.

After `model.bim` changes, click **Refresh** once in Desktop. Until then the new table is empty.

Colours, card borders and the page background come from one theme file,
`ga_analytics.Report/StaticResources/RegisteredResources/web_analytics_theme.json`,
so every page looks the same.

![Overview page, December 2016](../docs/screenshots/overview.jpg)

If the Postgres server or database is different on your machine, change it in
Desktop under *Transform data > Edit parameters* (`PostgresServer`,
`PostgresDatabase`), not in `model.bim`.
