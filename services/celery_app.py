"""Celery configuration shared by the API, worker and Flower."""

import os

from celery import Celery

redis_url = os.environ["REDIS_URL"]

app = Celery("nexova", broker=redis_url, backend=redis_url)
app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_track_started=True,
    result_expires=24 * 60 * 60,
    broker_connection_retry_on_startup=True,
)
