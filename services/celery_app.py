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
    broker_transport_options={
        "visibility_timeout": 300,
        "socket_connect_timeout": 5,
        "socket_timeout": 5,
    },
    redis_socket_connect_timeout=5,
    redis_socket_timeout=5,
    worker_prefetch_multiplier=1,
    imports=("services.telemetry.tasks",),
)
