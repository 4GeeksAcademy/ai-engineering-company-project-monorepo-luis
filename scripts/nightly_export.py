#!/usr/bin/env python3
"""Export a UTC day's telemetry snapshot and run the weekly pipeline."""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time as system_time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import Engine, select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.api.telemetry_storage import get_telemetry_engine, telemetry_events_table
from services.job_runner import JobRunClaimStatus, JobRunStatus, create_job_run, update_job_run

logger = logging.getLogger(__name__)
JOB_NAME = "nightly_export"


def resolve_target_date(value: Optional[str] = None) -> date:
    """Resolve the override, or use yesterday's UTC calendar date."""
    if value is None:
        return datetime.now(timezone.utc).date() - timedelta(days=1)
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("TARGET_DATE must be a valid date in YYYY-MM-DD format")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("TARGET_DATE must be a valid date in YYYY-MM-DD format") from exc


def export_snapshot(
    target_date: date,
    output_dir: Path,
    engine: Optional[Engine] = None,
) -> tuple[Path, bool]:
    """Write a complete snapshot without replacing an existing file."""
    destination = output_dir / f"telemetry_{target_date.isoformat()}.csv"
    if destination.exists():
        return destination, False

    start = datetime.combine(target_date, time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    statement = (
        select(telemetry_events_table)
        .where(
            telemetry_events_table.c.timestamp >= start,
            telemetry_events_table.c.timestamp < end,
        )
        .order_by(telemetry_events_table.c.timestamp, telemetry_events_table.c.id)
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    temporary_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".telemetry_{target_date.isoformat()}_",
            suffix=".tmp",
            dir=output_dir,
            delete=False,
        ) as snapshot:
            temporary_path = Path(snapshot.name)
            writer = csv.writer(snapshot)
            columns = list(telemetry_events_table.c.keys())
            writer.writerow(columns)
            target_engine = engine if engine is not None else get_telemetry_engine()
            with target_engine.connect() as connection:
                for row in connection.execute(statement).mappings():
                    writer.writerow(
                        [
                            json.dumps(row[column], ensure_ascii=False, sort_keys=True)
                            if column == "tags"
                            else row[column]
                            for column in columns
                        ]
                    )

        try:
            os.link(temporary_path, destination)
        except FileExistsError:
            return destination, False
        return destination, True
    finally:
        if temporary_path is not None:
            temporary_path.unlink()


def main() -> int:
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            "%(asctime)sZ %(levelname)s job=nightly_export %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        formatter.converter = system_time.gmtime
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    try:
        target_date = resolve_target_date(os.getenv("TARGET_DATE"))
    except ValueError as exc:
        logger.error("status=not_started %s", exc)
        return 1

    try:
        engine = get_telemetry_engine()
        claim = create_job_run(JOB_NAME, target_date, engine=engine)
    except Exception as exc:
        logger.error("status=not_started could not claim job: %s", type(exc).__name__)
        return 1

    if claim.status is not JobRunClaimStatus.STARTED:
        logger.info("status=skipped reason=%s target_date=%s", claim.status.value, target_date)
        return 0
    if claim.run_id is None:
        logger.error("status=unknown claimed job has no run ID")
        return 1

    logger.info("status=processing run_id=%s target_date=%s", claim.run_id, target_date)
    phase = "export"
    try:
        destination, created = export_snapshot(target_date, REPO_ROOT / "data" / "raw", engine=engine)
        logger.info(
            "status=processing snapshot=%s path=%s",
            "created" if created else "already_exists",
            destination,
        )
        phase = "pipeline"
        subprocess.run(
            [sys.executable, "-m", "data.pipelines.pipeline", "--mode", "scheduled"],
            cwd=REPO_ROOT,
            check=True,
        )
        phase = "completion"
        update_job_run(claim.run_id, JobRunStatus.COMPLETED, engine=engine)
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, subprocess.CalledProcessError):
            message = f"Pipeline subprocess exited with code {exc.returncode}"
        elif isinstance(exc, OSError) and exc.strerror:
            message = f"{phase} failed: {type(exc).__name__}: {exc.strerror}"
        else:
            message = f"{phase} failed: {type(exc).__name__}"
        try:
            update_job_run(claim.run_id, JobRunStatus.FAILED, engine=engine, error_message=message)
        except Exception as update_exc:
            logger.error(
                "status=unknown run_id=%s %s; could not record failure: %s",
                claim.run_id,
                message,
                type(update_exc).__name__,
            )
            return 1
        logger.error("status=failed run_id=%s %s", claim.run_id, message)
        return 1

    logger.info("status=completed run_id=%s target_date=%s", claim.run_id, target_date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
