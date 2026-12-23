"""Celery execution of the existing telemetry report."""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import UUID, uuid4

from celery.exceptions import Ignore, Reject, SoftTimeLimitExceeded
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import case, create_engine, exists, insert, or_, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError, SQLAlchemyError, TimeoutError as DatabaseTimeout

from services.api.routers.telemetry import TelemetryReportResponse
from services.api.task_storage import (
    RECORD_RETENTION,
    RESULT_RETENTION,
    dead_letters_table,
    get_task_engine,
    tasks_table,
    telemetry_tasks_table,
)
from services.api.telemetry_storage import get_telemetry_database_url
from services.celery_app import app
from services.telemetry.analysis import build_telemetry_report

logger = logging.getLogger(__name__)
LEASE_SECONDS = 110


class LeaseLost(RuntimeError):
    """A later delivery owns the task."""


def _utc_from_database(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _claim(task_id: UUID, token: UUID, delivery_attempt: int):
    now = datetime.now(timezone.utc)
    lease_available = or_(
        telemetry_tasks_table.c.lease_until.is_(None),
        telemetry_tasks_table.c.lease_until <= now,
    )
    unfinished = exists(
        select(tasks_table.c.task_id).where(
            tasks_table.c.task_id == task_id, tasks_table.c.finished_at.is_(None)
        )
    )
    with get_task_engine().begin() as connection:
        for exhausted in (False, True):
            attempts = telemetry_tasks_table.c.attempts
            statement = (
                update(telemetry_tasks_table)
                .where(
                    telemetry_tasks_table.c.task_id == task_id,
                    lease_available,
                    unfinished,
                    attempts >= 4 if exhausted else attempts < 4,
                )
                .values(
                    attempts=case(
                        (attempts >= 4, attempts),
                        (attempts + 1 < delivery_attempt, delivery_attempt),
                        else_=attempts + 1,
                    ),
                    lease_token=token,
                    lease_until=now + timedelta(seconds=LEASE_SECONDS),
                )
                .returning(telemetry_tasks_table)
            )
            claimed = connection.execute(statement).mappings().one_or_none()
            if claimed is not None:
                return ("exhausted" if exhausted else "claimed", claimed)
        row = connection.execute(
            select(telemetry_tasks_table, tasks_table.c.outcome)
            .join(tasks_table, telemetry_tasks_table.c.task_id == tasks_table.c.task_id)
            .where(telemetry_tasks_table.c.task_id == task_id)
        ).mappings().one_or_none()
        if row is None:
            raise ValueError("Report task is not registered")
        if row["outcome"] is not None:
            return (row["outcome"], row)
        return ("leased", row)


def _release(task_id: UUID, token: UUID) -> None:
    with get_task_engine().begin() as connection:
        result = connection.execute(
            update(telemetry_tasks_table)
            .where(
                telemetry_tasks_table.c.task_id == task_id,
                telemetry_tasks_table.c.lease_token == token,
            )
            .values(lease_token=None, lease_until=None)
        )
        if result.rowcount != 1:
            raise LeaseLost("Report task lease was lost")


def _finish(task_id: UUID, token: UUID, report, attempt: int, error: str | None) -> None:
    now = datetime.now(timezone.utc)
    with get_task_engine().begin() as connection:
        report_update = connection.execute(
            update(telemetry_tasks_table)
            .where(
                telemetry_tasks_table.c.task_id == task_id,
                telemetry_tasks_table.c.lease_token == token,
            )
            .values(result=report, lease_token=None, lease_until=None)
        )
        if report_update.rowcount != 1:
            raise LeaseLost("Report task lease was lost")
        task_update = connection.execute(
            update(tasks_table)
            .where(tasks_table.c.task_id == task_id, tasks_table.c.finished_at.is_(None))
            .values(
                finished_at=now,
                outcome="failure" if error else "success",
                result_expires_at=now + RESULT_RETENTION,
                purge_at=now + RECORD_RETENTION,
            )
        )
        if task_update.rowcount != 1:
            raise LeaseLost("Report task was already completed")
        if error is not None:
            connection.execute(
                insert(dead_letters_table).values(
                    task_id=task_id,
                    attempt_number=attempt,
                    error_message=error,
                    failed_at=now,
                    purge_at=now + RECORD_RETENTION,
                )
            )
    if error is not None:
        logger.error('task_id=%s attempt=%s state=dlq message="%s"', task_id, attempt, error)


@app.task(
    bind=True,
    name="telemetry.generate_report",
    max_retries=3,
    acks_late=True,
    reject_on_worker_lost=True,
    soft_time_limit=70,
    time_limit=90,
)
def generate_report(self, task_id: str):
    start_time = monotonic()
    token = uuid4()
    attempt = 0
    outcome = "error"
    try:
        identifier = UUID(task_id)
        if self.request.id != task_id:
            raise ValueError("Task identifier does not match the delivery")
        state, row = _claim(identifier, token, min(self.request.retries + 1, 4))
        if state == "success":
            outcome = "already_completed"
            return {"task_id": task_id}
        if state == "failure":
            outcome = "already_failed"
            raise RuntimeError("Telemetry report failed")
        if state == "leased":
            delay = max(
                1,
                math.ceil(
                    (_utc_from_database(row["lease_until"]) - datetime.now(timezone.utc))
                    .total_seconds()
                ) + 1,
            )
            try:
                self.apply_async(
                    args=[task_id], task_id=task_id, countdown=delay,
                    retries=self.request.retries,
                )
            except BrokerError as exc:
                logger.error(
                    'task_id=%s state=defer_failed error=%s message="Unable to defer task"',
                    task_id, type(exc).__name__,
                )
                raise Reject("Unable to defer task", requeue=True) from None
            outcome = "deferred"
            raise Ignore()
        attempt = row["attempts"]
        if state == "exhausted":
            _finish(identifier, token, None, attempt, "Worker lost after maximum attempts")
            outcome = "failure"
            logger.error(
                'task_id=%s attempt=%s state=failed error=worker_lost '
                'message="Worker lost after maximum attempts"',
                task_id, attempt,
            )
            raise RuntimeError("Telemetry report failed after maximum attempts")

        logger.info("task_id=%s attempt=%s state=started", task_id, attempt)
        try:
            url = make_url(get_telemetry_database_url())
            if url.drivername == "postgresql":
                url = url.set(drivername="postgresql+psycopg2")
            engine = create_engine(
                url,
                connect_args={"connect_timeout": 5, "options": "-c statement_timeout=60000"},
            )
            try:
                payload = build_telemetry_report(
                    _utc_from_database(row["start_utc"]),
                    _utc_from_database(row["end_utc"]),
                    engine=engine,
                )
            finally:
                engine.dispose()
            report = TelemetryReportResponse.model_validate(payload).model_dump(
                mode="json", by_alias=True
            )
        except (OperationalError, DatabaseTimeout, SoftTimeLimitExceeded) as exc:
            if attempt < 4 and self.request.retries < 3:
                _release(identifier, token)
                delay = 2 ** attempt
                logger.warning(
                    'task_id=%s attempt=%s state=retry delay=%s error=%s '
                    'message="Telemetry storage temporarily unavailable"',
                    task_id, attempt, delay, type(exc).__name__,
                )
                outcome = "retry"
                raise self.retry(
                    exc=RuntimeError("Telemetry storage temporarily unavailable"),
                    countdown=delay,
                ) from None
            _finish(identifier, token, None, attempt, "Telemetry storage temporarily unavailable")
            outcome = "failure"
            logger.error(
                'task_id=%s attempt=%s state=failed error=retry_exhausted '
                'message="Telemetry storage temporarily unavailable"',
                task_id, attempt,
            )
            raise RuntimeError("Telemetry report failed after maximum attempts") from None
        except Exception as exc:
            logger.error(
                'task_id=%s attempt=%s state=failed error=%s '
                'message="Telemetry report processing failed"',
                task_id, attempt, type(exc).__name__,
            )
            _finish(identifier, token, None, attempt, "Telemetry report processing failed")
            outcome = "failure"
            raise RuntimeError("Telemetry report processing failed") from None
        _finish(identifier, token, report, attempt, None)
        outcome = "success"
        logger.info("task_id=%s attempt=%s state=success", task_id, attempt)
        return {"task_id": task_id}
    except SoftTimeLimitExceeded:
        outcome = "timeout"
        logger.error(
            'task_id=%s attempt=%s state=timeout_outside_report '
            'message="Task timed out outside report processing"',
            task_id, attempt,
        )
        if attempt:
            raise Reject("Task timed out; requeueing", requeue=True) from None
        if self.request.retries < 3:
            raise self.retry(
                exc=RuntimeError("Task storage timed out"),
                countdown=2 ** (self.request.retries + 1),
            ) from None
        raise RuntimeError("Task timed out; DLQ persistence not assured") from None
    except (OperationalError, DatabaseTimeout) as exc:
        outcome = "storage_failure"
        if attempt == 0 and self.request.retries < 3:
            delay = 2 ** (self.request.retries + 1)
            logger.warning(
                'task_id=%s attempt=0 state=storage_retry delay=%s error=%s '
                'message="Task storage temporarily unavailable"',
                task_id, delay, type(exc).__name__,
            )
            outcome = "storage_retry"
            raise self.retry(
                exc=RuntimeError("Task storage temporarily unavailable"), countdown=delay
            ) from None
        logger.error(
            'task_id=%s attempt=%s state=storage_failed error=%s '
            'message="Task storage or DLQ persistence failed"',
            task_id, attempt, type(exc).__name__,
        )
        raise RuntimeError("Task storage or DLQ persistence failed") from None
    except SQLAlchemyError as exc:
        outcome = "storage_failure"
        logger.error(
            'task_id=%s attempt=%s state=storage_failed error=%s '
            'message="Task storage or DLQ persistence failed"',
            task_id, attempt, type(exc).__name__,
        )
        raise RuntimeError("Task storage or DLQ persistence failed") from None
    finally:
        elapsed = monotonic() - start_time
        logger.info(
            "task_id=%s attempt=%s state=attempt_finished outcome=%s duration_seconds=%.3f",
            task_id, attempt, outcome, elapsed,
        )
