"""Compare existing HTTP operations using synthetic, isolated data."""

import os
import platform
import statistics
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel
from tinydb import TinyDB

from packages.incident_analyzer import REQUIRED_COLUMNS
from services.api.database import set_engine
from services.api.main import app
from services.api.models import Asset, AssetEntry, AssetExit
from services.api.response_cache import response_cache
from services.api.telemetry_storage import (
    init_telemetry_db,
    set_telemetry_engine,
    store_telemetry_events,
)

ROWS = 50_000
INCIDENT_ROWS = 5_000
ASSETS = 300
MOVEMENTS_PER_TYPE = 5_000
SAMPLES = 5


def report_times(label, samples):
    print(
        f"{label}: min={min(samples):.2f} ms, "
        f"median={statistics.median(samples):.2f} ms, max={max(samples):.2f} ms"
    )
    print("  samples_ms:", ", ".join(f"{sample:.2f}" for sample in samples))


def main():
    csv_row = (
        "NXV-000001,2024-01-01,Synthetic Corp,TECHNICAL,"
        "Synthetic description,AGT-01,OPEN,synthetic@example.com,\n"
    )
    csv_data = (",".join(REQUIRED_COLUMNS) + "\n" + csv_row * ROWS).encode("utf-8")
    timestamp = datetime(2026, 11, 10, 12, tzinfo=timezone.utc)
    events = [
        {
            "timestamp": timestamp,
            "service": "backoffice",
            "event_type": "api_latency_recorded",
            "level": "info",
            "value": 42,
            "message": None,
            "tags": {"route_group": "inventory"},
        }
        for _ in range(ROWS)
    ]

    with tempfile.TemporaryDirectory() as temp_dir:
        env = os.environ.copy()
        env.update(
            NEXOVA_AUTH_DB_PATH=str(Path(temp_dir) / "auth.json"),
            NEXOVA_INCIDENTS_DB_PATH=str(Path(temp_dir) / "incidents.json"),
            JWT_SECRET_KEY="synthetic-benchmark-secret-at-least-32-bytes",
            ACCESS_TOKEN_EXPIRE_MINUTES="15",
        )
        for name in ("TELEMETRY_ENDPOINT", "DATABASE_URL", "SUPABASE_DB_URL", "REDIS_URL"):
            env.pop(name, None)
        incident = {
            "title": "Synthetic incident",
            "description": "Synthetic description",
            "category": "technical_failure",
            "origin": "internal",
            "branch": "central",
            "status": "open",
            "created_at": timestamp.isoformat(),
            "updated_at": timestamp.isoformat(),
        }
        with TinyDB(env["NEXOVA_INCIDENTS_DB_PATH"]) as database:
            database.table("incidents").insert_multiple([incident.copy() for _ in range(INCIDENT_ROWS)])

        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        inventory_engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(inventory_engine)
        with inventory_engine.begin() as connection:
            connection.execute(
                insert(Asset),
                [
                    {"id": i, "name": f"Asset {i}", "sku": f"SKU-{i}",
                     "category": "hardware", "office": "Valencia"}
                    for i in range(1, ASSETS + 1)
                ],
            )
            for model, extra in (
                (AssetEntry, {"supplier": "Synthetic supplier"}),
                (AssetExit, {"exit_type": "consumption"}),
            ):
                connection.execute(
                    insert(model),
                    [
                        {"asset_id": i % ASSETS + 1, "quantity": 1, "office": "Valencia",
                         "created_at": timestamp, "user_uuid": "synthetic", **extra}
                        for i in range(MOVEMENTS_PER_TYPE)
                    ],
                )
        set_engine(inventory_engine)
        init_telemetry_db(engine)
        store_telemetry_events(events, engine=engine)
        set_telemetry_engine(engine)
        try:
            with patch.dict(os.environ, env, clear=True), patch(
                "services.api.main.init_db", lambda: None
            ), TestClient(app) as client:
                credentials = {
                    "email": "benchmark@example.com",
                    "password": "synthetic-password",
                }
                registration = client.post("/users", json=credentials)
                registration.raise_for_status()
                login = client.post("/auth/login", json=credentials)
                login.raise_for_status()
                headers = {"Authorization": "Bearer " + login.json()["access_token"]}
                params = {
                    "start_date": "2026-11-10T00:00:00Z",
                    "end_date": "2026-11-11T00:00:00Z",
                }

                def incident_request():
                    response = client.post(
                        "/api/incidents/analyze",
                        headers=headers,
                        files={"file": ("synthetic.csv", csv_data, "text/csv")},
                    )
                    response.raise_for_status()
                    if response.json()["valid_records"] != ROWS:
                        raise RuntimeError("Unexpected incident analysis result")

                def report_request():
                    response = client.get("/telemetry/report/sync", params=params)
                    response.raise_for_status()
                    counts = response.json()["metrics"]["events_per_day"]
                    if sum(item["count"] for item in counts) != ROWS:
                        raise RuntimeError("Unexpected telemetry report result")

                def summary_request():
                    response = client.get("/api/incidents/summary")
                    response.raise_for_status()
                    if response.json()["total"] != INCIDENT_ROWS:
                        raise RuntimeError("Unexpected incident summary")
                    return len(response.content)

                def incident_list_request():
                    response = client.get("/api/incidents")
                    response.raise_for_status()
                    if len(response.json()) != INCIDENT_ROWS:
                        raise RuntimeError("Unexpected incident list")
                    return len(response.content)

                def product_list_request():
                    response = client.get("/inventory/products")
                    response.raise_for_status()
                    if len(response.json()) != ASSETS:
                        raise RuntimeError("Unexpected product list")
                    return len(response.content)

                def order_list_request():
                    response = client.get("/inventory/orders")
                    response.raise_for_status()
                    if len(response.json()) != MOVEMENTS_PER_TYPE * 2:
                        raise RuntimeError("Unexpected inventory orders")
                    return len(response.content)

                def measure(request, clear_cache=False):
                    samples = []
                    for _ in range(SAMPLES):
                        if clear_cache:
                            response_cache.clear()
                        start = perf_counter()
                        request()
                        samples.append((perf_counter() - start) * 1000)
                    return samples

                print(f"Python {platform.python_version()}, {platform.platform()}")
                print(f"Rows/events: {ROWS}; CSV bytes: {len(csv_data)}; samples: {SAMPLES}")
                print(
                    f"Incident records: {INCIDENT_ROWS}; assets: {ASSETS}; "
                    f"inventory movements: {MOVEMENTS_PER_TYPE * 2}"
                )
                incident_request()
                report_times("incidents", measure(incident_request))
                response_cache.clear()
                report_request()
                report_times("telemetry (cache cold)", measure(report_request, clear_cache=True))
                report_times("telemetry (cache warm)", measure(report_request))
                for label, request, cold in (
                    ("incident summary (cache cold)", summary_request, True),
                    ("incident list", incident_list_request, False),
                    ("inventory products (cache cold)", product_list_request, True),
                    ("inventory orders", order_list_request, False),
                ):
                    response_cache.clear()
                    print(f"{label} response bytes: {request()}")
                    report_times(label, measure(request, clear_cache=cold))
        finally:
            response_cache.clear()
            set_telemetry_engine(None)
            set_engine(None)
            engine.dispose()
            inventory_engine.dispose()


if __name__ == "__main__":
    main()
