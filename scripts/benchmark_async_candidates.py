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
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from packages.incident_analyzer import REQUIRED_COLUMNS
from services.api.main import app
from services.api.response_cache import response_cache
from services.api.telemetry_storage import (
    init_telemetry_db,
    set_telemetry_engine,
    store_telemetry_events,
)

ROWS = 50_000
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
            JWT_SECRET_KEY="synthetic-benchmark-secret-at-least-32-bytes",
            ACCESS_TOKEN_EXPIRE_MINUTES="15",
        )
        env.pop("TELEMETRY_ENDPOINT", None)
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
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
                incident_request()
                report_times("incidents", measure(incident_request))
                response_cache.clear()
                report_request()
                report_times("telemetry (cache cold)", measure(report_request, clear_cache=True))
                report_times("telemetry (cache warm)", measure(report_request))
        finally:
            response_cache.clear()
            set_telemetry_engine(None)
            engine.dispose()


if __name__ == "__main__":
    main()
