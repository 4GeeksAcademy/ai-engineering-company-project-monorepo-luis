"""Run the nightly job at 02:00 UTC and supervise its process group."""

import logging
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event

ROOT = Path(__file__).resolve().parents[1]
logger = logging.getLogger("nightly_scheduler")
stop = Event()
worker = None


def next_run(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(timezone.utc)
    scheduled = now.replace(hour=2, minute=0, second=0, microsecond=0)
    return scheduled if scheduled > now else scheduled + timedelta(days=1)


def request_stop(signum, frame):
    stop.set()
    if worker is not None and worker.poll() is None:
        try:
            os.killpg(worker.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass


def main() -> int:
    global worker
    formatter = logging.Formatter(
        "%(asctime)sZ %(levelname)s job=nightly_export %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    formatter.converter = time.gmtime
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(os.getenv(name, "").strip() for name in ("SUPABASE_DB_URL", "DATABASE_URL")):
        logger.error("status=not_started PostgreSQL connection is not configured")
        return 1
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    while not stop.is_set():
        now = datetime.now(timezone.utc)
        scheduled = next_run(now)
        logger.info("status=scheduled next_run=%s", scheduled.isoformat())
        if stop.wait((scheduled - now).total_seconds()):
            break
        if stop.is_set():
            break
        worker = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "nightly_export.py")],
            cwd=ROOT,
            start_new_session=True,
        )
        if stop.is_set():
            request_stop(signal.SIGTERM, None)
        while worker.poll() is None:
            if stop.wait(1):
                try:
                    worker.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    logger.error("status=unknown worker did not stop; terminating process group")
                    try:
                        os.killpg(worker.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    worker.wait()
                break
        logger.info("status=worker_exited exit_code=%s", worker.returncode)
        worker = None

    logger.info("status=stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
