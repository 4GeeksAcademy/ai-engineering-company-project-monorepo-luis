"""Persistence and state transitions for background job runs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from typing import Optional
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Index,
    MetaData,
    String,
    Table,
    Text,
    Uuid,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from services.api.telemetry_storage import get_telemetry_engine

DEFAULT_STALE_AFTER = timedelta(minutes=30)

job_runs_metadata = MetaData()
job_runs_table = Table(
    "job_runs",
    job_runs_metadata,
    Column("id", Uuid, primary_key=True, default=uuid4),
    Column("job_name", String, nullable=False),
    Column("target_date", Date, nullable=False),
    Column("status", String(20), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("error_message", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint(
        "status IN ('pending', 'processing', 'completed', 'failed')",
        name="chk_job_runs_status",
    ),
    CheckConstraint(
        "finished_at IS NULL OR (started_at IS NOT NULL AND finished_at >= started_at)",
        name="chk_job_runs_finished_after_started",
    ),
)

Index(
    "idx_job_runs_job_name_target_date",
    job_runs_table.c.job_name,
    job_runs_table.c.target_date,
)
Index(
    "uq_job_runs_processing_job_name",
    job_runs_table.c.job_name,
    unique=True,
    postgresql_where=job_runs_table.c.status == "processing",
    sqlite_where=job_runs_table.c.status == "processing",
)
active_or_completed = job_runs_table.c.status.in_(("processing", "completed"))
Index(
    "uq_job_runs_active_or_completed_date",
    job_runs_table.c.job_name,
    job_runs_table.c.target_date,
    unique=True,
    postgresql_where=active_or_completed,
    sqlite_where=active_or_completed,
)


class JobRunStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class JobRunClaimStatus(str, Enum):
    STARTED = "started"
    ALREADY_PROCESSING = "already_processing"
    ALREADY_COMPLETED = "already_completed"


@dataclass(frozen=True)
class JobRunClaim:
    status: JobRunClaimStatus
    run_id: Optional[UUID] = None


class JobRunTransitionError(RuntimeError):
    """Raised when a job run cannot make the requested state transition."""


def _validate_job_name(job_name: str) -> None:
    if not job_name or not job_name.strip():
        raise ValueError("job_name must not be empty")


def _validate_target_date(target_date: date) -> None:
    if not isinstance(target_date, date) or isinstance(target_date, datetime):
        raise ValueError("target_date must be a date, not a datetime")


def _normalize_now(now: Optional[datetime]) -> datetime:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return current.astimezone(timezone.utc)


def _has_processing_lock(connection: Connection, job_name: str) -> bool:
    statement = (
        select(job_runs_table.c.id)
        .where(
            job_runs_table.c.job_name == job_name,
            job_runs_table.c.status == JobRunStatus.PROCESSING.value,
        )
        .limit(1)
    )
    return connection.execute(statement).scalar_one_or_none() is not None


def _has_completed_for_date(connection: Connection, job_name: str, target_date: date) -> bool:
    statement = (
        select(job_runs_table.c.id)
        .where(
            job_runs_table.c.job_name == job_name,
            job_runs_table.c.target_date == target_date,
            job_runs_table.c.status == JobRunStatus.COMPLETED.value,
        )
        .limit(1)
    )
    return connection.execute(statement).scalar_one_or_none() is not None


def has_processing_lock(
    job_name: str = "nightly_export",
    engine: Optional[Engine] = None,
) -> bool:
    """Return whether a processing row currently holds this job's lock."""
    _validate_job_name(job_name)
    target_engine = engine or get_telemetry_engine()
    with target_engine.connect() as connection:
        return _has_processing_lock(connection, job_name)


def has_completed_for_date(
    job_name: str,
    target_date: date,
    engine: Optional[Engine] = None,
) -> bool:
    """Return whether this job has completed for the target date."""
    _validate_job_name(job_name)
    _validate_target_date(target_date)
    target_engine = engine or get_telemetry_engine()
    with target_engine.connect() as connection:
        return _has_completed_for_date(connection, job_name, target_date)


def create_job_run(
    job_name: str,
    target_date: date,
    engine: Optional[Engine] = None,
    *,
    now: Optional[datetime] = None,
    stale_after: timedelta = DEFAULT_STALE_AFTER,
) -> JobRunClaim:
    """Create and atomically claim a run, or report why it was not started.

    The pending row and transition to processing commit together, before the caller
    performs work. Partial unique indexes make lock and date-idempotency races safe.
    """
    _validate_job_name(job_name)
    _validate_target_date(target_date)
    current = _normalize_now(now)
    if stale_after <= timedelta(0):
        raise ValueError("stale_after must be greater than zero")

    target_engine = engine or get_telemetry_engine()
    run_id = uuid4()
    stale_before = current - stale_after
    stale_message = f"Processing exceeded the {int(stale_after.total_seconds() // 60)} minute timeout."

    try:
        with target_engine.begin() as connection:
            connection.execute(
                update(job_runs_table)
                .where(
                    job_runs_table.c.job_name == job_name,
                    job_runs_table.c.status == JobRunStatus.PROCESSING.value,
                    job_runs_table.c.started_at <= stale_before,
                )
                .values(
                    status=JobRunStatus.FAILED.value,
                    finished_at=current,
                    error_message=stale_message,
                )
            )

            if _has_completed_for_date(connection, job_name, target_date):
                return JobRunClaim(JobRunClaimStatus.ALREADY_COMPLETED)
            if _has_processing_lock(connection, job_name):
                return JobRunClaim(JobRunClaimStatus.ALREADY_PROCESSING)

            connection.execute(
                insert(job_runs_table).values(
                    id=run_id,
                    job_name=job_name,
                    target_date=target_date,
                    status=JobRunStatus.PENDING.value,
                    created_at=current,
                )
            )
            result = connection.execute(
                update(job_runs_table)
                .where(
                    job_runs_table.c.id == run_id,
                    job_runs_table.c.status == JobRunStatus.PENDING.value,
                )
                .values(
                    status=JobRunStatus.PROCESSING.value,
                    started_at=current,
                )
            )
            if result.rowcount != 1:
                raise JobRunTransitionError(f"Could not start job run {run_id}")
    except IntegrityError:
        # Another transaction may have acquired the job lock or completed this date
        # after the checks above. Only suppress a confirmed idempotency/lock conflict.
        with target_engine.connect() as connection:
            if _has_completed_for_date(connection, job_name, target_date):
                return JobRunClaim(JobRunClaimStatus.ALREADY_COMPLETED)
            if _has_processing_lock(connection, job_name):
                return JobRunClaim(JobRunClaimStatus.ALREADY_PROCESSING)
        raise

    return JobRunClaim(JobRunClaimStatus.STARTED, run_id)


def update_job_run(
    run_id: UUID,
    status: JobRunStatus,
    engine: Optional[Engine] = None,
    *,
    error_message: Optional[str] = None,
    now: Optional[datetime] = None,
) -> None:
    """Finish a processing run as completed or failed."""
    if status not in (JobRunStatus.COMPLETED, JobRunStatus.FAILED):
        raise ValueError("A processing run can only finish as completed or failed")
    if status is JobRunStatus.FAILED and not error_message:
        raise ValueError("error_message is required when a job run fails")

    current = _normalize_now(now)
    target_engine = engine or get_telemetry_engine()
    with target_engine.begin() as connection:
        result = connection.execute(
            update(job_runs_table)
            .where(
                job_runs_table.c.id == run_id,
                job_runs_table.c.status == JobRunStatus.PROCESSING.value,
            )
            .values(
                status=status.value,
                finished_at=current,
                error_message=error_message if status is JobRunStatus.FAILED else None,
            )
        )
        if result.rowcount != 1:
            raise JobRunTransitionError(f"Job run {run_id} is not processing")
