"""Public task status for telemetry reports."""

import logging
import os
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.exc import SQLAlchemyError

from services.api.task_storage import get_task, get_telemetry_result

router = APIRouter(prefix="/tasks", tags=["Tasks"])
logger = logging.getLogger(__name__)


class TaskStatusResponse(BaseModel):
    task_id: str
    status: Literal["pending", "started", "success", "failure"]
    result: dict[str, Any] | None = None


@router.get(
    "/{task_id}",
    response_model=TaskStatusResponse,
    responses={
        404: {"description": "Task not found."},
        410: {"description": "Task result expired."},
        503: {"description": "Task storage or broker unavailable."},
    },
)
def get_task_status(task_id: UUID, response: Response) -> TaskStatusResponse:
    response.headers["Cache-Control"] = "no-store"
    try:
        record = get_task(task_id)
        if record is None or record["visibility"] != "public" or record["task_name"] != "telemetry.report":
            raise HTTPException(status_code=404, detail="Task not found")
        now = datetime.now(timezone.utc)
        expires = record["result_expires_at"]
        if expires is not None:
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=timezone.utc)
            if expires <= now:
                raise HTTPException(status_code=410, detail="Task result expired")
        if record["outcome"] == "success":
            result = get_telemetry_result(task_id, now=now)
            if result is None:
                raise HTTPException(status_code=503, detail="Task result unavailable")
            return TaskStatusResponse(task_id=str(task_id), status="success", result=result)
        if record["outcome"] == "failure":
            return TaskStatusResponse(task_id=str(task_id), status="failure")
    except (SQLAlchemyError, RuntimeError, ValueError) as exc:
        logger.error("task_id=%s state=status_storage_failed error=%s", task_id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Task storage unavailable") from None

    if not os.environ.get("REDIS_URL", "").strip():
        logger.error("task_id=%s state=status_configuration_missing", task_id)
        raise HTTPException(status_code=503, detail="Task broker not configured")

    from kombu.exceptions import OperationalError as BrokerError
    from redis.exceptions import RedisError
    from services.celery_app import app

    try:
        state = app.AsyncResult(str(task_id)).state
    except (BrokerError, RedisError, OSError) as exc:
        logger.error("task_id=%s state=status_broker_failed error=%s", task_id, type(exc).__name__)
        raise HTTPException(status_code=503, detail="Task status unavailable") from None
    status: Literal["pending", "started", "success", "failure"]
    if state in ("PENDING", "RECEIVED", "RETRY"):
        status = "pending"
    elif state == "STARTED":
        status = "started"
    elif state in ("FAILURE", "REVOKED"):
        status = "failure"
    else:
        logger.error("task_id=%s state=unexpected_backend_state", task_id)
        raise HTTPException(status_code=503, detail="Task status unavailable")
    return TaskStatusResponse(task_id=str(task_id), status=status)
