"""Publish telemetry tasks and recover unconfirmed publications."""

import logging
import time
from datetime import datetime, timedelta, timezone
from uuid import UUID

from celery import Celery
from kombu.exceptions import OperationalError as BrokerError
from redis.exceptions import RedisError
from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError

from services.api import task_storage
from services.api.task_storage import tasks_table, telemetry_outbox_table
from services.celery_app import app

logger = logging.getLogger(__name__)
publisher = Celery("nexova-publisher")
publisher.conf.update(app.conf)
publisher.conf.result_backend = None
RECOVERY_DELAY_SECONDS = 30
POLL_INTERVAL_SECONDS = 5
BATCH_SIZE = 100


def publish(task_id: UUID) -> None:
    publisher.send_task(
        "telemetry.generate_report",
        args=[str(task_id)],
        task_id=str(task_id),
        retry=False,
    )
    try:
        remove_from_outbox(task_id)
    except SQLAlchemyError as exc:
        logger.error(
            "task_id=%s state=outbox_cleanup_failed error=%s", task_id, type(exc).__name__
        )


def remove_from_outbox(task_id: UUID) -> None:
    with task_storage.get_task_engine().begin() as connection:
        connection.execute(
            delete(telemetry_outbox_table).where(telemetry_outbox_table.c.task_id == task_id)
        )


def recover_pending() -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=RECOVERY_DELAY_SECONDS)
    with task_storage.get_task_engine().connect() as connection:
        entries = connection.execute(
            select(telemetry_outbox_table.c.task_id, tasks_table.c.outcome)
            .join(tasks_table, telemetry_outbox_table.c.task_id == tasks_table.c.task_id)
            .where(telemetry_outbox_table.c.created_at <= cutoff)
            .order_by(telemetry_outbox_table.c.created_at, telemetry_outbox_table.c.task_id)
            .limit(BATCH_SIZE)
        ).all()
    for task_id, outcome in entries:
        if outcome is not None:
            remove_from_outbox(task_id)
        else:
            publish(task_id)
            logger.info("task_id=%s state=outbox_republished", task_id)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            recover_pending()
        except (BrokerError, RedisError, OSError, SQLAlchemyError) as exc:
            logger.error("state=outbox_recovery_failed error=%s", type(exc).__name__)
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
