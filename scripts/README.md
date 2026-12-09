# `scripts` folder

This folder contains **helper scripts** for the monorepo: development automation, maintenance utilities, repetitive tasks (setup, lint, migrations, data generation, etc.), and internal tooling.

- **Main purpose**: group support tools that do not belong to a specific app, agent, or pipeline but make the team’s work easier.
- **Recommendation**: document each script (what it does, parameters, requirements, usage examples) and keep them reproducible (and safe) across environments.

## `analyze.py` — Incident File Analyzer

CLI tool to analyze Nexova helpdesk incident CSV exports for volume, valid/invalid breakdown, categories distribution, and satisfaction scores without leaking customer PII.

### Usage

```bash
# Run analysis on the official fixture
python scripts/analyze.py data/raw/incidents-nexova.csv

# Or run from inside scripts/ directory
cd scripts
python analyze.py incidents-nexova.csv
```

### Options
- `--export`: Automatically export summary metrics to `results.csv` without interactive prompting.
- `--no-export`: Skip export without prompting.
- `-o <filename>`, `--output <filename>`: Specify custom destination path for the exported summary CSV.

### Testing

```bash
python -m unittest discover -s packages/incident_analyzer/tests -v
```

## `nightly_export.py` — Nightly telemetry job

Run `python scripts/nightly_export.py` from the repository root with
`SUPABASE_DB_URL` or PostgreSQL `DATABASE_URL` set and the API Python dependencies
installed. `TARGET_DATE=YYYY-MM-DD` optionally selects a UTC date; otherwise the
previous UTC day is used. It exports all telemetry columns to
`data/raw/telemetry_YYYY-MM-DD.csv`, with JSON-formatted `tags`, without replacing
an existing snapshot. The output directory must support hard links.

Apply `services/api/migrations/003_job_runs.sql` before running with an authorized
backend role. The job claims `job_runs`, exports the snapshot and invokes the
existing weekly pipeline with `--mode scheduled`. The pipeline processes the
previous completed ISO week, independently of `TARGET_DATE`; the CSV is backup
only. Repeated completed dates and concurrent jobs are skipped. A failed
subprocess marks the job failed.

Snapshots are ignored by Git and may contain sensitive operational data; protect
their storage and access. A scheduler has not yet been configured. Abrupt
termination may require manual recovery as described in `services/README.md`.

The focused checks run with
`uv run --locked --project services/api python -m pytest services/api/tests/test_nightly_export.py services/api/tests/test_job_runner.py -q`.
For the PostgreSQL concurrency and real pipeline check, set `NIGHTLY_TEST_DATABASE_URL` to a
**disposable, empty** PostgreSQL database named `nightly_stage4_test`, then run
`uv run --locked --project services/api python -m pytest services/api/tests/test_nightly_postgres.py -q`.
The check applies migrations and writes synthetic rows; it does not clean up the database.
Without that variable the PostgreSQL check is skipped.

> _Spanish version: [README.es.md](./README.es.md)._
