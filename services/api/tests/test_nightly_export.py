import csv
import json
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.exc import OperationalError

from scripts import nightly_export
from services.api.telemetry_storage import telemetry_events_table, telemetry_metadata
from services.job_runner import create_job_run, job_runs_metadata, job_runs_table


@pytest.fixture
def job_environment(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    telemetry_metadata.create_all(engine)
    job_runs_metadata.create_all(engine)
    monkeypatch.setattr(nightly_export, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(nightly_export, "get_telemetry_engine", lambda: engine)
    monkeypatch.setenv("TARGET_DATE", "2026-12-01")
    yield engine
    engine.dispose()


def test_target_date_uses_utc_yesterday_and_validates_override(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == timezone.utc
            return cls(2026, 12, 1, 0, 5, tzinfo=timezone.utc)

    monkeypatch.setattr(nightly_export, "datetime", FixedDatetime)
    assert nightly_export.resolve_target_date() == date(2026, 11, 30)
    assert nightly_export.resolve_target_date("2026-12-01") == date(2026, 12, 1)
    for invalid in ("", "2026-1-01", "2026-02-29", "20261201"):
        with pytest.raises(ValueError, match="TARGET_DATE"):
            nightly_export.resolve_target_date(invalid)


def test_snapshot_boundaries_and_no_overwrite(job_environment, tmp_path):
    engine = job_environment
    midnight = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with engine.begin() as connection:
        for timestamp in (
            midnight - timedelta(microseconds=1),
            midnight,
            midnight + timedelta(days=1, microseconds=-1),
            midnight + timedelta(days=1),
        ):
            connection.execute(
                insert(telemetry_events_table).values(
                    id=uuid4(), timestamp=timestamp, service="test",
                    event_type="synthetic", level="info", tags={"value": "a,b"},
                )
            )

    path, created = nightly_export.export_snapshot(date(2026, 12, 1), tmp_path, engine)
    assert created
    with path.open(encoding="utf-8", newline="") as snapshot:
        rows = list(csv.DictReader(snapshot))
    assert len(rows) == 2
    assert list(rows[0]) == list(telemetry_events_table.c.keys())
    assert json.loads(rows[0]["tags"]) == {"value": "a,b"}
    original = path.read_bytes()
    assert nightly_export.export_snapshot(date(2026, 12, 1), tmp_path, engine) == (path, False)
    assert path.read_bytes() == original


def test_completed_job_skips_export_and_pipeline(job_environment, monkeypatch):
    calls = []
    monkeypatch.setattr(nightly_export.subprocess, "run", lambda *args, **kwargs: calls.append((args, kwargs)))

    assert nightly_export.main() == 0
    assert len(calls) == 1
    assert calls[0][0][0] == [
        sys.executable, "-m", "data.pipelines.pipeline", "--mode", "scheduled",
    ]
    assert calls[0][1]["check"] is True
    monkeypatch.setattr(
        nightly_export, "export_snapshot",
        lambda *args, **kwargs: pytest.fail("duplicate exported again"),
    )
    assert nightly_export.main() == 0
    assert len(calls) == 1
    with job_environment.connect() as connection:
        rows = connection.execute(select(job_runs_table)).all()
    assert len(rows) == 1
    assert rows[0].status == "completed"
    assert rows[0].started_at is not None and rows[0].finished_at is not None


def test_processing_job_skips_work(job_environment, monkeypatch):
    create_job_run("nightly_export", date(2026, 11, 30), engine=job_environment)
    monkeypatch.setattr(
        nightly_export, "export_snapshot",
        lambda *args, **kwargs: pytest.fail("locked job exported"),
    )
    monkeypatch.setattr(
        nightly_export.subprocess, "run",
        lambda *args, **kwargs: pytest.fail("locked job started pipeline"),
    )
    assert nightly_export.main() == 0


@pytest.mark.parametrize("phase", ["export", "pipeline"])
def test_failures_record_failed_and_release_lock(job_environment, monkeypatch, phase):
    if phase == "export":
        def fail_export(*args, **kwargs):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(nightly_export, "export_snapshot", fail_export)
        monkeypatch.setattr(
            nightly_export.subprocess, "run",
            lambda *args, **kwargs: pytest.fail("pipeline started after export failure"),
        )
    else:
        def fail_pipeline(*args, **kwargs):
            raise subprocess.CalledProcessError(7, args[0])

        monkeypatch.setattr(nightly_export.subprocess, "run", fail_pipeline)

    assert nightly_export.main() == 1
    with job_environment.connect() as connection:
        row = connection.execute(select(job_runs_table)).one()
    assert row.status == "failed"
    assert row.started_at is not None and row.finished_at is not None
    assert ("No space left" if phase == "export" else "code 7") in row.error_message
    assert create_job_run("nightly_export", date(2026, 12, 1), engine=job_environment).run_id


def test_export_failure_does_not_leave_partial_snapshot(job_environment, tmp_path):
    telemetry_metadata.drop_all(job_environment)
    with pytest.raises(OperationalError):
        nightly_export.export_snapshot(date(2026, 12, 1), tmp_path, job_environment)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("status", "exit_code"), [("COMPLETED", 0), ("FAILED", 1), ("SKIPPED", 1)])
def test_pipeline_cli_status_exit_code(monkeypatch, status, exit_code):
    from data.pipelines import pipeline

    monkeypatch.setattr(sys, "argv", ["pipeline"])
    monkeypatch.setattr(pipeline, "weekly_business_performance_pipeline", lambda **kwargs: {"status": status})
    assert pipeline.main() == exit_code
