from datetime import date, datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import create_engine, insert, select
from sqlalchemy.exc import IntegrityError

from services.job_runner import (
    JobRunClaimStatus,
    JobRunStatus,
    JobRunTransitionError,
    create_job_run,
    has_completed_for_date,
    has_processing_lock,
    job_runs_metadata,
    job_runs_table,
    update_job_run,
)


@pytest.fixture
def engine():
    test_engine = create_engine("sqlite:///:memory:")
    job_runs_metadata.create_all(test_engine)
    yield test_engine
    test_engine.dispose()


def test_job_run_claim_and_completion_are_idempotent(engine):
    target_date = date(2026, 12, 1)

    first = create_job_run("nightly_export", target_date, engine=engine)
    assert first.status is JobRunClaimStatus.STARTED
    assert isinstance(first.run_id, UUID)
    assert has_processing_lock(engine=engine)

    update_job_run(first.run_id, JobRunStatus.COMPLETED, engine=engine)

    assert not has_processing_lock(engine=engine)
    assert has_completed_for_date("nightly_export", target_date, engine=engine)
    duplicate = create_job_run("nightly_export", target_date, engine=engine)
    assert duplicate.status is JobRunClaimStatus.ALREADY_COMPLETED

    with engine.connect() as connection:
        runs = connection.execute(select(job_runs_table)).all()
    assert len(runs) == 1
    assert runs[0].status == JobRunStatus.COMPLETED.value


def test_processing_lock_is_global_to_job_name(engine):
    first = create_job_run("nightly_export", date(2026, 12, 1), engine=engine)

    second = create_job_run("nightly_export", date(2026, 12, 2), engine=engine)

    assert first.status is JobRunClaimStatus.STARTED
    assert second.status is JobRunClaimStatus.ALREADY_PROCESSING
    with engine.connect() as connection:
        runs = connection.execute(select(job_runs_table)).all()
    assert len(runs) == 1


def test_database_indexes_enforce_lock_and_completed_date_uniqueness(engine):
    first = create_job_run("nightly_export", date(2026, 12, 1), engine=engine)
    started_at = datetime(2026, 12, 1, tzinfo=timezone.utc)

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                insert(job_runs_table).values(
                    job_name="nightly_export",
                    target_date=date(2026, 12, 2),
                    status=JobRunStatus.PROCESSING.value,
                    started_at=started_at,
                )
            )

    update_job_run(first.run_id, JobRunStatus.COMPLETED, engine=engine)
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                insert(job_runs_table).values(
                    job_name="nightly_export",
                    target_date=date(2026, 12, 1),
                    status=JobRunStatus.PROCESSING.value,
                    started_at=started_at,
                )
            )


def test_failed_run_can_be_retried_for_same_date(engine):
    target_date = date(2026, 12, 1)
    first = create_job_run("nightly_export", target_date, engine=engine)

    update_job_run(
        first.run_id,
        JobRunStatus.FAILED,
        engine=engine,
        error_message="pipeline failed",
    )
    retry = create_job_run("nightly_export", target_date, engine=engine)

    assert retry.status is JobRunClaimStatus.STARTED
    with engine.connect() as connection:
        runs = connection.execute(
            select(job_runs_table).order_by(job_runs_table.c.created_at)
        ).all()
    assert [run.status for run in runs] == [
        JobRunStatus.FAILED.value,
        JobRunStatus.PROCESSING.value,
    ]
    assert runs[0].error_message == "pipeline failed"


def test_stale_processing_run_is_failed_before_new_claim(engine):
    started_at = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    first = create_job_run(
        "nightly_export",
        date(2026, 11, 30),
        engine=engine,
        now=started_at,
    )

    next_run = create_job_run(
        "nightly_export",
        date(2026, 12, 1),
        engine=engine,
        now=started_at + timedelta(minutes=31),
    )

    assert next_run.status is JobRunClaimStatus.STARTED
    with engine.connect() as connection:
        runs = connection.execute(
            select(job_runs_table).order_by(job_runs_table.c.created_at)
        ).all()
    assert runs[0].status == JobRunStatus.FAILED.value
    assert "30 minute timeout" in runs[0].error_message
    assert runs[1].status == JobRunStatus.PROCESSING.value


def test_invalid_final_transition_is_rejected(engine):
    run = create_job_run("nightly_export", date(2026, 12, 1), engine=engine)
    update_job_run(run.run_id, JobRunStatus.COMPLETED, engine=engine)

    with pytest.raises(JobRunTransitionError, match="is not processing"):
        update_job_run(
            run.run_id,
            JobRunStatus.FAILED,
            engine=engine,
            error_message="late failure",
        )
