"""Shared task registry and terminal failure storage."""

from __future__ import annotations

import argparse
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    Index,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    Uuid,
    create_engine,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine, RowMapping, make_url

RESULT_RETENTION = timedelta(hours=24)
RECORD_RETENTION = timedelta(days=30)

task_metadata = MetaData()
tasks_table = Table(
    "async_tasks",
    task_metadata,
    Column("task_id", Uuid, primary_key=True),
    Column("task_name", String(100), nullable=False),
    Column("visibility", String(10), nullable=False),
    Column("owner_id", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("outcome", String(10), nullable=True),
    Column("result_expires_at", DateTime(timezone=True), nullable=True),
    Column("purge_at", DateTime(timezone=True), nullable=True),
    CheckConstraint(
        "(visibility = 'public' AND owner_id IS NULL) OR "
        "(visibility = 'private' AND owner_id IS NOT NULL AND owner_id > 0)",
        name="chk_async_tasks_visibility",
    ),
    CheckConstraint(
        "(finished_at IS NULL AND outcome IS NULL AND result_expires_at IS NULL AND purge_at IS NULL) OR "
        "(finished_at IS NOT NULL AND outcome IS NOT NULL AND outcome IN ('success', 'failure') "
        "AND result_expires_at IS NOT NULL AND purge_at IS NOT NULL "
        "AND finished_at >= created_at AND result_expires_at > finished_at AND purge_at > result_expires_at)",
        name="chk_async_tasks_completion",
    ),
)
dead_letters_table = Table(
    "async_task_dead_letters",
    task_metadata,
    Column("task_id", Uuid, primary_key=True),
    Column("attempt_number", Integer, nullable=False),
    Column("error_message", String(1024), nullable=False),
    Column("failed_at", DateTime(timezone=True), nullable=False),
    Column("purge_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("attempt_number > 0", name="chk_async_dlq_attempt"),
    CheckConstraint("purge_at > failed_at", name="chk_async_dlq_retention"),
)
telemetry_tasks_table = Table(
    "async_telemetry_reports",
    task_metadata,
    Column("task_id", Uuid, primary_key=True),
    Column("start_utc", DateTime(timezone=True), nullable=False),
    Column("end_utc", DateTime(timezone=True), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("lease_token", Uuid, nullable=True),
    Column("lease_until", DateTime(timezone=True), nullable=True),
    Column("result", JSON(none_as_null=True), nullable=True),
    CheckConstraint("end_utc > start_utc", name="chk_async_report_range"),
    CheckConstraint("attempts >= 0 AND attempts <= 4", name="chk_async_report_attempts"),
    CheckConstraint(
        "(lease_token IS NULL AND lease_until IS NULL) OR "
        "(lease_token IS NOT NULL AND lease_until IS NOT NULL)",
        name="chk_async_report_lease",
    ),
)
telemetry_outbox_table = Table(
    "async_telemetry_outbox",
    task_metadata,
    Column("task_id", Uuid, primary_key=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("idx_async_tasks_purge_at", tasks_table.c.purge_at)
Index("idx_async_dlq_purge_at", dead_letters_table.c.purge_at)
Index("idx_async_telemetry_outbox_created_at", telemetry_outbox_table.c.created_at)


@lru_cache(maxsize=1)
def get_task_engine() -> Engine:
    raw_url = os.environ.get("TASK_DATABASE_URL", "").strip()
    if not raw_url:
        raise RuntimeError("TASK_DATABASE_URL is required for task storage")
    if raw_url.startswith("postgres://"):
        raw_url = "postgresql://" + raw_url[len("postgres://"):]
    url = make_url(raw_url)
    if url.drivername == "sqlite":
        if not url.database or not os.path.isabs(url.database):
            raise ValueError("TASK_DATABASE_URL must use an absolute SQLite file path")
        return create_engine(url, connect_args={"timeout": 30, "check_same_thread": False})
    if url.get_backend_name() != "postgresql":
        raise ValueError("TASK_DATABASE_URL must use SQLite or PostgreSQL")
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg2")
    if url.drivername == "postgresql+psycopg2":
        return create_engine(
            url, connect_args={"connect_timeout": 5, "options": "-c statement_timeout=60000"}
        )
    return create_engine(url)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc)


def init_sqlite(engine: Optional[Engine] = None) -> None:
    target = engine if engine is not None else get_task_engine()
    if target.dialect.name != "sqlite":
        raise ValueError("PostgreSQL requires the task storage migration")
    task_metadata.create_all(target)


def register_task(
    task_id: UUID,
    task_name: str,
    visibility: str,
    owner_id: Optional[int],
    *,
    engine: Optional[Engine] = None,
) -> None:
    if not task_name.strip() or len(task_name) > 100:
        raise ValueError("task_name must contain 1 to 100 characters")
    if not (
        (visibility == "public" and owner_id is None)
        or (visibility == "private" and owner_id is not None and owner_id > 0)
    ):
        raise ValueError("invalid task visibility and owner")
    target = engine if engine is not None else get_task_engine()
    with target.begin() as connection:
        connection.execute(
            insert(tasks_table).values(
                task_id=task_id,
                task_name=task_name,
                visibility=visibility,
                owner_id=owner_id,
                created_at=datetime.now(timezone.utc),
            )
        )


def register_telemetry_report(
    task_id: UUID,
    start_utc: datetime,
    end_utc: datetime,
    *,
    engine: Optional[Engine] = None,
) -> None:
    start = _utc(start_utc)
    end = _utc(end_utc)
    if start >= end:
        raise ValueError("start_utc must be before end_utc")
    target = engine if engine is not None else get_task_engine()
    with target.begin() as connection:
        created_at = datetime.now(timezone.utc)
        connection.execute(
            insert(tasks_table).values(
                task_id=task_id,
                task_name="telemetry.report",
                visibility="public",
                owner_id=None,
                created_at=created_at,
            )
        )
        connection.execute(
            insert(telemetry_tasks_table).values(
                task_id=task_id, start_utc=start, end_utc=end, attempts=0
            )
        )
        connection.execute(
            insert(telemetry_outbox_table).values(task_id=task_id, created_at=created_at)
        )


def get_task(task_id: UUID, *, engine: Optional[Engine] = None) -> Optional[RowMapping]:
    target = engine if engine is not None else get_task_engine()
    with target.connect() as connection:
        return connection.execute(
            select(tasks_table).where(tasks_table.c.task_id == task_id)
        ).mappings().one_or_none()


def get_telemetry_result(
    task_id: UUID, *, now: datetime, engine: Optional[Engine] = None
) -> Optional[dict[str, Any]]:
    target = engine if engine is not None else get_task_engine()
    with target.connect() as connection:
        return connection.execute(
            select(telemetry_tasks_table.c.result)
            .join(tasks_table, telemetry_tasks_table.c.task_id == tasks_table.c.task_id)
            .where(
                tasks_table.c.task_id == task_id,
                tasks_table.c.outcome == "success",
                tasks_table.c.result_expires_at > _utc(now),
            )
        ).scalar_one_or_none()


def finish_task(
    task_id: UUID,
    *,
    finished_at: datetime,
    attempt_number: Optional[int] = None,
    safe_error_message: Optional[str] = None,
    engine: Optional[Engine] = None,
) -> None:
    failed = attempt_number is not None or safe_error_message is not None
    if failed and (
        attempt_number is None
        or attempt_number < 1
        or safe_error_message is None
        or not safe_error_message.strip()
        or len(safe_error_message) > 1024
    ):
        raise ValueError("a terminal failure requires an attempt number and sanitized error message")
    finished = _utc(finished_at)
    target = engine if engine is not None else get_task_engine()
    with target.begin() as connection:
        result = connection.execute(
            update(tasks_table)
            .where(tasks_table.c.task_id == task_id, tasks_table.c.finished_at.is_(None))
            .values(
                finished_at=finished,
                outcome="failure" if failed else "success",
                result_expires_at=finished + RESULT_RETENTION,
                purge_at=finished + RECORD_RETENTION,
            )
        )
        if result.rowcount != 1:
            raise RuntimeError("task does not exist or is already finished")
        if failed:
            connection.execute(
                insert(dead_letters_table).values(
                    task_id=task_id,
                    attempt_number=attempt_number,
                    error_message=safe_error_message,
                    failed_at=finished,
                    purge_at=finished + RECORD_RETENTION,
                )
            )


def purge_expired(*, now: datetime, engine: Optional[Engine] = None) -> tuple[int, int]:
    cutoff = _utc(now)
    target = engine if engine is not None else get_task_engine()
    with target.begin() as connection:
        expired_results = select(tasks_table.c.task_id).where(
            tasks_table.c.result_expires_at <= cutoff
        )
        connection.execute(
            update(telemetry_tasks_table)
            .where(telemetry_tasks_table.c.task_id.in_(expired_results))
            .values(result=None)
        )
        expired_tasks = select(tasks_table.c.task_id).where(tasks_table.c.purge_at <= cutoff)
        connection.execute(
            delete(telemetry_outbox_table).where(
                telemetry_outbox_table.c.task_id.in_(expired_tasks)
            )
        )
        connection.execute(
            delete(telemetry_tasks_table).where(
                telemetry_tasks_table.c.task_id.in_(expired_tasks)
            )
        )
        dlq = connection.execute(
            delete(dead_letters_table).where(dead_letters_table.c.purge_at <= cutoff)
        ).rowcount
        tasks = connection.execute(
            delete(tasks_table).where(tasks_table.c.purge_at <= cutoff)
        ).rowcount
    return tasks, dlq


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage task storage")
    parser.add_argument("command", choices=("init-sqlite", "purge-expired"))
    args = parser.parse_args()
    if args.command == "init-sqlite":
        init_sqlite()
        print("Task storage initialized")
    else:
        tasks, failures = purge_expired(now=datetime.now(timezone.utc))
        print(f"Removed {tasks} task records and {failures} DLQ records")


if __name__ == "__main__":
    main()
