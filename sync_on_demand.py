#!/usr/bin/env python3
"""On-demand GLONASS sync for the GitHub Actions loop.

The web app writes a request to
`gazelle_app/main_data/backups/_glonass_sync_request` when the user opens or
refreshes the page. This worker checks that document every 30 seconds and runs
the GLONASS/PPR sync only when a request exists or the data is older than a day.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import firebase_admin
from firebase_admin import credentials, firestore

MIN_INTERVAL_SECONDS = int(os.getenv("GLONASS_MIN_INTERVAL_SECONDS", "600"))
MAX_AGE_SECONDS = int(os.getenv("GLONASS_MAX_AGE_SECONDS", "86400"))
CHECK_SECONDS = int(os.getenv("GLONASS_CHECK_SECONDS", "30"))
RUN_SECONDS = int(os.getenv("GLONASS_RUN_SECONDS", "19800"))
ROOT = Path(__file__).resolve().parent
REQUEST_PATH = ("gazelle_app", "main_data", "backups", "_glonass_sync_request")


def log(message: str) -> None:
    print(f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {message}", flush=True)


def init_db():
    raw = os.getenv("FIREBASE_CREDENTIALS", "").strip()
    if not raw:
        raise RuntimeError("FIREBASE_CREDENTIALS is not set")
    credential = credentials.Certificate(json.loads(raw)) if raw.startswith("{") else credentials.Certificate(raw)
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credential)
    return firestore.client()


def to_seconds(value) -> float:
    if value is None:
        return 0.0
    if hasattr(value, "timestamp"):
        try:
            return float(value.timestamp())
        except Exception:
            return 0.0
    if isinstance(value, (int, float)):
        return float(value) / (1000 if value > 1e12 else 1)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def run_step(name: str, args: list[str]) -> bool:
    log(f"run {name}")
    try:
        result = subprocess.run(
            [sys.executable, *args],
            cwd=ROOT,
            env=os.environ.copy(),
            timeout=180,
            check=False,
        )
        log(f"{name} exit={result.returncode}")
        return result.returncode == 0
    except Exception as error:
        log(f"{name} failed: {type(error).__name__}: {error}")
        return False


def sync_once(db) -> None:
    run_step("glonass", ["sync_glonass.py"])
    if os.getenv("PPR_CLIENT_ID") and os.getenv("PPR_CLIENT_SECRET"):
        run_step("ppr", ["sync_ppr.py", "--days", "3"])
    run_step("v2", ["sync_v2.py"])


def check_once(db) -> None:
    status = db.collection("glonass_sync").document("status").get()
    last_run = to_seconds((status.to_dict() or {}).get("lastRun")) if status.exists else 0.0
    now = time.time()
    request_ref = db.document("/".join(REQUEST_PATH))
    request = request_ref.get()
    requested = request.exists
    stale = last_run == 0 or now - last_run >= MAX_AGE_SECONDS
    fresh_enough = last_run > 0 and now - last_run < MIN_INTERVAL_SECONDS

    if not requested and not stale:
        return
    if fresh_enough:
        if requested:
            request_ref.delete()
            log("request ignored: data is fresh")
        return

    reason = "request" if requested else "daily safety"
    log(f"sync start: {reason}; last_run={int(now - last_run) if last_run else 'never'}s ago")
    try:
        sync_once(db)
    finally:
        if requested:
            request_ref.delete()
            log("request removed")


def main() -> int:
    db = init_db()
    deadline = time.monotonic() + RUN_SECONDS
    log(f"on-demand worker started; check={CHECK_SECONDS}s interval={MIN_INTERVAL_SECONDS}s")
    while time.monotonic() < deadline:
        try:
            check_once(db)
        except Exception as error:
            log(f"check failed: {type(error).__name__}: {error}")
        time.sleep(CHECK_SECONDS)
    log("worker finished")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
