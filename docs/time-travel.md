# Time travel in Iceberg and DuckLake

Every change to a table makes a new version (a snapshot), and the old ones stay
readable. This is the output of `python -m ingestion.time_travel` on 1 January
2027, before the maintenance DAG expired any version. It reads each table as it
was at the end of each day that has a version.

```
Iceberg: bronze.ga.ga_sessions
               version  time (UTC)            sessions  first day   last day    revenue
   6826940403356809298  2026-12-23 09:25:16     24,341  2016-12-01  2016-12-07
   7961670119551643459  2026-12-24 10:15:24     79,124  2016-12-01  2016-12-31
   4539228204806260321  2026-12-30 04:24:55    275,941  2016-12-01  2017-03-31

DuckLake: silver.slv_sessions
               version  time (UTC)            sessions  first day   last day    revenue
                     8  2026-12-23 10:59:30     24,341  2016-12-01  2016-12-07  $47,110.97
                   101  2026-12-24 10:15:29     79,124  2016-12-01  2016-12-31  $167,324.05
                   192  2026-12-25 09:38:05     79,124  2016-12-01  2016-12-31  $167,324.05
                   274  2026-12-28 11:22:52     79,124  2016-12-01  2016-12-31  $167,324.05
                   763  2026-12-30 04:33:33    275,941  2016-12-01  2017-03-31  $539,908.50
                   785  2026-12-31 12:00:27    275,941  2016-12-01  2017-03-31  $539,908.50

DuckLake: gold.fct_sessions
               version  time (UTC)            sessions  first day   last day    revenue
                   192  2026-12-25 09:38:05     24,341  2016-12-01  2016-12-07  $47,110.97
                   274  2026-12-28 11:22:52     79,124  2016-12-01  2016-12-31  $167,324.05
                   763  2026-12-30 04:33:33    275,941  2016-12-01  2017-03-31  $539,908.50
                   785  2026-12-31 12:00:27    275,941  2016-12-01  2017-03-31  $539,908.50
```

What it shows:

- **Iceberg (bronze).** The version of 23 December still has only the first week of
  data: 24,341 sessions. The next one has all of December, the last one all
  four months.
- **DuckLake (silver and gold).** The same numbers as bronze for the same data,
  with the revenue at that time. Gold follows one step behind silver: on 25 December
  silver already had all of December, and gold still had one week.

The version can also be used directly in SQL:

```sql
SELECT count(*) FROM lake.silver.slv_sessions AT (VERSION => 8);   -- 24,341
```

The maintenance DAG expires versions older than 7 days, so the oldest lines above
cannot be read again after it has run. Newer versions can. Run the script again to
see which ones are left.
