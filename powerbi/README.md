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

# Copy gold into Postgres for Power BI, and print the metric values from the Ossie SQL.
# In Airflow the publish DAG does this copy after every gold build:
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
3. Add a new page with the **+** next to the page names. On it, add a **Table** visual
   and tick every metric (folder *Metrics*, table *sessions*).
4. **It works if the table shows the same numbers `publish_serving` printed.**
   Tick `channels > channel_grouping` too, to test a join.
5. Close Desktop without saving, so the extra page is not kept.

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
| Overview | One month against the month before it: sessions, users, revenue, conversion rate, average order value and bounce rate, each with its change; sessions and revenue per day; month comparison table; filters for month, device, country and channel | Built |
| Acquisition | Which channels and campaigns bring sessions, purchases and revenue: sessions, revenue and conversion rate by channel, all traffic sources, and the named campaigns | Built |
| Funnel | Where sessions stop before buying: sessions that reach each step, the share lost after each step, cart abandonment, and the steps by channel and by device | Built |
| Products | What sells and what does not: product revenue by category, best-selling products, and products that were viewed but never bought; filters for month and category | Built |
| Audience | Who visits and how well they convert: bounce rate and conversion rate by device, countries with their sessions, bounce rate and conversion rate, and sessions by browser | Built |

The Overview page opens with March 2017 picked and compares it with the month before.
The header, the chart titles and the table name both months. The month is saved in the
filter: when a newer month is loaded, pick it and save the report.

- **All months:** the cards add up every month, without a change, and the header says
  which months. The daily charts and the table always need two months, so they stay on
  the latest month and the one before. Their titles say so.
- **Change** (▲ or ▼): counts and money change in percent, rates in points (pts).
  Green is better and red is worse. For bounce rate a fall is better. The cards and the
  table use the same measures for this.
- **No month before:** when the month before is not loaded, as for December 2016,
  the header says so and every change is empty.
- **Daily charts:** the solid line is the month shown, the dashed line the month
  before. With February picked, the dashed line stops at day 28, because the month
  filter also limits the days on the axis. The totals still cover all of January.
- **Purchases** is Google's count of transactions, the same count average order
  value divides by.

The cards on every page show the change only when one month is picked. With all months
together there is no month before to compare with. For the drop-off cards on Funnel a
fall is better. "Products viewed, but never bought" has no change.

The month filter shows months as `Dec 2016`, in date order, on every page. It uses
`dates[month_label]`, a column that `semantic/build_powerbi.py` adds to the model.

The numbers come from metrics in the Ossie model. The `month_comparison` table in
`model.bim` only holds row names, texts, colours and the rule for small sources on the
Acquisition page, and is written by
`semantic/build_powerbi.py`.

The Acquisition page adds up every month when no month is picked, and its header
says which months are shown. The headline is a text measure, so it follows the
filters. The orange bar is the highest one in each chart. The three charts list the
channels in the same order, by sessions. Campaigns named `Unknown` (about 97% of
sessions) are left out of the campaign table only.

These three charts have a drill down: right-click a bar and choose **Drill down** to see
the sources of that channel, and **Drill up** to go back. Only the chart that was clicked
changes. After drilling down, the conversion rate chart shows only sources with 100 or
more sessions (or the biggest source, when none has that many), because one purchase in
two sessions would be a rate of 50%.

The buttons at the top of every page change the page. The orange one is the page that is
open. In Desktop, hold Ctrl while clicking them.

The Funnel page also adds up every month when no month is picked. A session counts
for every step it reached, even if it skipped an earlier one. The share lost after a
step looks only at the sessions that reached that step. Cart abandonment is different
from the share lost after add to cart: it counts carts without a purchase, not carts
without a checkout.

The Audience page adds up every month when no month is picked. The devices are listed by
sessions, the same order in both charts. The orange bar is the highest one, so for bounce
rate it is the worst device. Users counts different browsers, not people, so the users of
the devices or months do not have to add up to the total.

The Products page has filters for month and category only, because the product data has
no device, country or channel. A product here is all its sizes and colour codes together
(`product_group`), because a product is often viewed under one code and sold under
another. Total product revenue is $80 lower than the revenue on the other pages, which
comes from sessions; use it to compare products, not as the total of the shop.

The category chart has a drill down: right-click a bar and choose **Drill down** to see
the products of that category, and **Drill up** to go back. Only this chart changes, and
the orange bar is then the highest product of the category.

After `model.bim` changes, click **Refresh** once in Desktop. Until then the new table is empty.

The orange line on top of each card, chart and table is an orange box behind it, named
after it with `_line` at the end. When a box is moved or resized, its line must move too.

Every colour comes from one theme file,
`ga_analytics.Report/StaticResources/RegisteredResources/web_analytics_theme.json`.
The colours are the ycotek colours. Red and green are only used for a bad or good change,
always with a triangle. The pages hold no colours of their own; they point to a place in
the `dataColors` list:

| Place | Used for |
|---|---|
| 1 | Bars, key values, this month |
| 2 | Highlight: highest bar, Purchase bar on Funnel, open page, lines on top of the boxes |
| 3 | Quiet text |
| 4 | Page background and filter boxes |
| 5 | Card outlines and table lines |
| 6 | Second series: month before, funnel steps, filter outlines |
| 7 | Cards |
| 8 | Titles, table headers and text |
| 9, 10 | Better and worse |

Power BI lets a page use the first 8 places only. To change the look, change the colours
in this file, also where they repeat under `visualStyles`, and run
`python -m semantic.build_powerbi`, because the measures that return a colour read them too.

The logo is `ycotek_logo.png` in the same folder.

![Overview page, March 2017 against February 2017](../docs/screenshots/overview.jpg)

![Acquisition page, December 2016 to March 2017](../docs/screenshots/acquisition.jpg)

![Funnel page, December 2016 to March 2017](../docs/screenshots/funnel.jpg)

![Products page, December 2016 to March 2017](../docs/screenshots/products.jpg)

![Audience page, December 2016 to March 2017](../docs/screenshots/audience.jpg)

If the Postgres server or database is different on your machine, change it in
Desktop under *Transform data > Edit parameters* (`PostgresServer`,
`PostgresDatabase`), not in `model.bim`.
