# Web Analytics Lakehouse + AI

Google Analytics sessions for the Google Merchandise Store, from raw data to
a governed lakehouse, a Power BI report and an AI analyst you can chat with.

> Status: **week 1, setup.** Repository rules and CI first; the local stack
> and a synthetic sample come next. BigQuery ingestion starts once GCP access
> is available.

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
| Unit tests (pytest) | added with the first Python module |
| Secret scan (gitleaks, full history) | active |
| Docker stack smoke test (clean clone, `compose up`) | added with the Docker stack |
| dbt build on a small fixture | added with the dbt project |
| Ossie validation and converter run | added with `semantic/` |
| SQL and DAX parity | added with the Power BI model |

## Repository layout

```
Makefile                  shortcuts: make help
docs/decisions.md         decision log (why we chose what we chose)
.github/workflows/ci.yml  CI
```

The full layout from the guide (`docker-compose.yml`, `airflow/`,
`ingestion/`, `dbt/`, `semantic/`, `agent/`, `web/`, `powerbi/`) is added
step by step.

## Corrections to AI-assisted suggestions

The guide asks us to record where AI-generated suggestions needed fixing.
Each row says what was suggested, what was wrong, and how it was fixed.

| Area | First suggestion | What was wrong | Fix |
|---|---|---|---|
