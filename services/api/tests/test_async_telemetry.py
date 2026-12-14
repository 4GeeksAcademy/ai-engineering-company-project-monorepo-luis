"""Focused tests for asynchronous telemetry reports."""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest
from celery.exceptions import Retry
from fastapi.testclient import TestClient
from kombu.exceptions import OperationalError as BrokerError
from sqlalchemy import create_engine, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.pool import StaticPool

from services.api import task_storage
from services.api.main import app

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 1, 2, tzinfo=timezone.utc)


@pytest.fixture
def queue_context(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:6379/15")
    monkeypatch.delenv("TASK_DATABASE_URL", raising=False)
    monkeypatch.setenv("JWT_SECRET_KEY", "synthetic_jwt_secret_key_at_least_32_bytes_long")
    monkeypatch.setenv("ACCESS_TOKEN_EXPIRE_MINUTES", "15")
    monkeypatch.delenv("TELEMETRY_ENDPOINT", raising=False)
    monkeypatch.setattr("services.api.main.init_db", lambda: None)
    engine = create_engine(
        "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    task_storage.init_sqlite(engine)
    monkeypatch.setattr(task_storage, "get_task_engine", lambda: engine)
    from services.celery_app import app as celery_app
    from services.telemetry import tasks

    monkeypatch.setattr(tasks, "get_task_engine", lambda: engine)
    with TestClient(app) as client:
        yield client, engine, celery_app, tasks
    engine.dispose()


def test_enqueue_sends_only_id_and_reports_unconfirmed_publish(queue_context):
    client, engine, _, _ = queue_context
    from services.api.task_dispatch import publisher

    with patch.object(publisher, "send_task") as send:
        response = client.get(
            "/telemetry/report",
            params={"start_date": START.isoformat(), "end_date": END.isoformat()},
        )
    assert response.status_code == 202
    task_id = response.json()["task_id"]
    assert task_storage.get_task(UUID(task_id), engine=engine)["visibility"] == "public"
    send.assert_called_once_with(
        "telemetry.generate_report", args=[task_id], task_id=task_id, retry=False
    )

    with patch.object(publisher, "send_task", side_effect=BrokerError("secret detail")):
        failed = client.get("/telemetry/report")
    assert failed.status_code == 503
    assert "secret detail" not in failed.text
    assert task_storage.get_task(UUID(failed.json()["task_id"]), engine=engine) is not None
    with engine.connect() as conn:
        pending = conn.execute(select(task_storage.telemetry_outbox_table.c.task_id)).scalars().all()
    assert pending == [UUID(failed.json()["task_id"])]


def test_status_privacy_expiration_and_backend_mapping(queue_context):
    client, engine, celery_app, _ = queue_context
    task_id = uuid4()
    task_storage.register_telemetry_report(task_id, START, END, engine=engine)
    private = uuid4()
    task_storage.register_task(private, "private.report", "private", 7, engine=engine)
    assert client.get(f"/tasks/{private}").status_code == 404
    assert client.get(f"/tasks/{uuid4()}").status_code == 404
    for internal, public in (
        ("PENDING", "pending"), ("RECEIVED", "pending"), ("RETRY", "pending"),
        ("STARTED", "started"), ("FAILURE", "failure"),
    ):
        with patch.object(celery_app, "AsyncResult", return_value=Mock(state=internal)):
            response = client.get(f"/tasks/{task_id}")
        assert response.status_code == 200
        assert response.json() == {"task_id": str(task_id), "status": public, "result": None}

    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        conn.execute(
            update(task_storage.tasks_table).where(task_storage.tasks_table.c.task_id == task_id)
            .values(
                created_at=now - timedelta(days=2),
                finished_at=now - timedelta(days=2),
                outcome="failure",
                result_expires_at=now - timedelta(days=1),
                purge_at=now + timedelta(days=28),
            )
        )
    assert client.get(f"/tasks/{task_id}").status_code == 410


def test_retries_backoff_and_terminal_dlq(queue_context, monkeypatch):
    _, engine, _, tasks = queue_context
    task_id = uuid4()
    task_storage.register_telemetry_report(task_id, START, END, engine=engine)
    monkeypatch.setattr(tasks, "get_telemetry_database_url", lambda: "postgresql://localhost/test")
    monkeypatch.setattr(
        tasks, "create_engine",
        Mock(side_effect=OperationalError("statement", {}, Exception("secret detail"))),
    )
    for retry_count in range(4):
        tasks.generate_report.push_request(id=str(task_id), retries=retry_count, called_directly=False)
        try:
            if retry_count < 3:
                with patch.object(tasks.generate_report, "retry", side_effect=Retry()) as retry:
                    with pytest.raises(Retry):
                        tasks.generate_report.run(str(task_id))
                assert retry.call_args.kwargs["countdown"] == 2 ** (retry_count + 1)
            else:
                with pytest.raises(RuntimeError, match="failed after maximum attempts") as error:
                    tasks.generate_report.run(str(task_id))
                assert "secret detail" not in str(error.value)
        finally:
            tasks.generate_report.pop_request()
    with engine.connect() as conn:
        row = conn.execute(
            select(task_storage.dead_letters_table).where(
                task_storage.dead_letters_table.c.task_id == task_id
            )
        ).mappings().one()
    assert row["attempt_number"] == 4
    assert row["error_message"] == "Telemetry storage temporarily unavailable"


def test_duplicate_success_does_not_repeat_report(queue_context, monkeypatch):
    client, engine, _, tasks = queue_context
    task_id = uuid4()
    task_storage.register_telemetry_report(task_id, START, END, engine=engine)
    monkeypatch.setattr(tasks, "get_telemetry_database_url", lambda: "postgresql://localhost/test")
    monkeypatch.setattr(tasks, "create_engine", lambda *args, **kwargs: Mock())
    build = Mock(return_value={
        "period": {"from": START.isoformat(), "to": END.isoformat()},
        "metrics": {
            "events_per_day": [], "error_rate_by_type": [],
            "latency_by_route_group": [], "auth_failure_rate": [],
        },
    })
    monkeypatch.setattr(tasks, "build_telemetry_report", build)
    for _ in range(2):
        tasks.generate_report.push_request(id=str(task_id), retries=0, called_directly=False)
        try:
            assert tasks.generate_report.run(str(task_id)) == {"task_id": str(task_id)}
        finally:
            tasks.generate_report.pop_request()
    assert build.call_count == 1
    result = client.get(f"/tasks/{task_id}")
    assert result.status_code == 200 and result.json()["status"] == "success"
    assert result.json()["result"]["metrics"]["events_per_day"] == []


def test_dlq_write_failure_rolls_back_completion(queue_context, monkeypatch):
    _, engine, _, tasks = queue_context
    task_id = uuid4()
    task_storage.register_telemetry_report(task_id, START, END, engine=engine)
    monkeypatch.setattr(tasks, "get_telemetry_database_url", lambda: "postgresql://localhost/test")
    monkeypatch.setattr(
        tasks, "create_engine",
        Mock(side_effect=OperationalError("statement", {}, Exception("synthetic"))),
    )
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER reject_dlq BEFORE INSERT ON async_task_dead_letters "
            "BEGIN SELECT RAISE(FAIL, 'synthetic'); END"
        )
    tasks.generate_report.push_request(id=str(task_id), retries=3, called_directly=False)
    try:
        with pytest.raises(RuntimeError, match="DLQ persistence failed"):
            tasks.generate_report.run(str(task_id))
    finally:
        tasks.generate_report.pop_request()
    assert task_storage.get_task(task_id, engine=engine)["outcome"] is None
    with engine.connect() as conn:
        assert conn.execute(select(task_storage.dead_letters_table)).first() is None


def test_outbox_registration_failure_rolls_back_task(queue_context):
    _, engine, _, _ = queue_context
    task_id = uuid4()
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TRIGGER reject_outbox BEFORE INSERT ON async_telemetry_outbox "
            "BEGIN SELECT RAISE(FAIL, 'synthetic'); END"
        )
    with pytest.raises(IntegrityError):
        task_storage.register_telemetry_report(task_id, START, END, engine=engine)
    assert task_storage.get_task(task_id, engine=engine) is None
    with engine.connect() as conn:
        assert conn.execute(select(task_storage.telemetry_tasks_table)).first() is None


def test_unconfirmed_publication_is_recovered(queue_context):
    client, engine, _, _ = queue_context
    from services.api.task_dispatch import publisher, recover_pending

    with patch.object(publisher, "send_task", side_effect=BrokerError("synthetic")):
        response = client.get("/telemetry/report")
    assert response.status_code == 503
    task_id = UUID(response.json()["task_id"])
    with engine.begin() as conn:
        conn.execute(
            update(task_storage.telemetry_outbox_table)
            .where(task_storage.telemetry_outbox_table.c.task_id == task_id)
            .values(created_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        )
    with patch.object(publisher, "send_task", side_effect=BrokerError("synthetic")):
        with pytest.raises(BrokerError):
            recover_pending()
    with engine.connect() as conn:
        assert conn.execute(select(task_storage.telemetry_outbox_table)).first() is not None
    with patch.object(publisher, "send_task") as send:
        recover_pending()
        recover_pending()
    send.assert_called_once_with(
        "telemetry.generate_report", args=[str(task_id)], task_id=str(task_id), retry=False
    )
    with engine.connect() as conn:
        assert conn.execute(select(task_storage.telemetry_outbox_table)).first() is None
