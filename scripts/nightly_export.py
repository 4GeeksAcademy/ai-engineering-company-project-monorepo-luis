#!/usr/bin/env python3
"""Export a UTC day's telemetry snapshot; pipeline orchestration is not yet enabled."""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import sys
import tempfile
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import Engine, select

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from services.api.telemetry_storage import get_telemetry_engine, telemetry_events_table

logger = logging.getLogger(__name__)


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
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        target_date = resolve_target_date(os.getenv("TARGET_DATE"))
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    try:
        destination, created = export_snapshot(target_date, REPO_ROOT / "data" / "raw")
    except Exception as exc:
        logger.error("Telemetry snapshot export failed: %s", type(exc).__name__)
        return 1
    logger.info("Telemetry snapshot %s: %s", "created" if created else "already exists", destination)
    return 0


if __name__ == "__main__":
    sys.exit(main())
