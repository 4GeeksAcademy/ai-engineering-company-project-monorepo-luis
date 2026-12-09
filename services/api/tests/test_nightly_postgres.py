"""Integration checks for a disposable PostgreSQL database only."""

import csv
import os
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.engine import make_url

from scripts import nightly_export
from scripts.nightly_export import export_snapshot
from services.api.telemetry_storage import telemetry_events_table
from services.job_runner import JobRunStatus, job_runs_table, update_job_run

REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def postgres_engine():
    url = os.getenv("NIGHTLY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("NIGHTLY_TEST_DATABASE_URL is not configured")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or parsed.database != "nightly_stage4_test":
        pytest.fail("Integration checks require the dedicated nightly_stage4_test PostgreSQL database")
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            existing = connection.execute(
                text("SELECT to_regclass('public.job_runs'), to_regclass('public.telemetry_events')")
            ).one()
            if any(existing):
                pytest.fail("The dedicated test database must be empty")
            migrations = REPO_ROOT / "services" / "api" / "migrations"
            for name in ("001_telemetry_events.sql", "003_job_runs.sql"):
                connection.exec_driver_sql((migrations / name).read_text(encoding="utf-8"))
        yield engine
    finally:
        engine.dispose()


def test_postgres_snapshot_and_simultaneous_job_claims(postgres_engine, tmp_path, monkeypatch):
    midnight = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with postgres_engine.begin() as connection:
        for timestamp in (
            midnight - timedelta(microseconds=1),
            midnight,
            midnight + timedelta(days=1, microseconds=-1),
            midnight + timedelta(days=1),
        ):
            connection.execute(
                insert(telemetry_events_table).values(
                    id=uuid4(), timestamp=timestamp, service="test",
                    event_type="synthetic", level="info", tags={"synthetic": True},
                )
            )
    path, created = export_snapshot(date(2026, 12, 1), tmp_path, postgres_engine)
    with path.open(encoding="utf-8", newline="") as snapshot:
        rows = list(csv.DictReader(snapshot))
    assert created and len(rows) == 2
    assert export_snapshot(date(2026, 12, 1), tmp_path, postgres_engine) == (path, False)

    code = (
        "import os, sys\n"
        "from datetime import date\n"
        "from sqlalchemy import create_engine\n"
        "from services.job_runner import create_job_run\n"
        "engine = create_engine(os.environ['NIGHTLY_TEST_DATABASE_URL'])\n"
        "print('ready', flush=True)\n"
        "sys.stdin.readline()\n"
        "print(create_job_run('nightly_export', date(2026, 12, 1), engine=engine).status.value, flush=True)\n"
        "engine.dispose()\n"
    )
    children = []
    try:
        for _ in range(2):
            children.append(
                subprocess.Popen(
                    [sys.executable, "-c", code], cwd=REPO_ROOT,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True,
                )
            )
        for child in children:
            assert child.stdout is not None
            assert child.stdout.readline().strip() == "ready"
        for child in children:
            assert child.stdin is not None
            child.stdin.write("go\n")
            child.stdin.flush()
        results = []
        for child in children:
            stdout, stderr = child.communicate(timeout=30)
            assert child.returncode == 0, stderr
            results.append(stdout.strip())
        assert sorted(results) == ["already_processing", "started"]
        with postgres_engine.connect() as connection:
            runs = connection.execute(select(job_runs_table)).all()
        assert len(runs) == 1 and runs[0].status == "processing"
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate()

    update_job_run(runs[0].id, JobRunStatus.FAILED, postgres_engine, error_message="Concurrent claim test completed")
    monkeypatch.setattr(nightly_export, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(nightly_export, "get_telemetry_engine", lambda: postgres_engine)
    monkeypatch.setenv("TARGET_DATE", "2026-12-01")
    monkeypatch.setenv("SUPABASE_DB_URL", os.environ["NIGHTLY_TEST_DATABASE_URL"])
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    monkeypatch.setenv("PREFECT_HOME", str(tmp_path / "prefect"))
    monkeypatch.setenv("PREFECT_SERVER_ANALYTICS_ENABLED", "false")
    assert nightly_export.main() == 0

    with postgres_engine.connect() as connection:
        runs = connection.execute(select(job_runs_table)).all()
        pipeline_statuses = connection.execute(
            text("SELECT status FROM reporting.pipeline_execution_logs")
        ).scalars().all()
    assert sorted(run.status for run in runs) == ["completed", "failed"]
    assert pipeline_statuses == ["COMPLETED"]
