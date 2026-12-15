#!/usr/bin/env python3
"""Mirror live main_data telemetry and PPR fuel into main_v2.

GLONASS and PPR write to the legacy ``gazelle_app/main_data`` document.
The v58 application reads ``gazelle_app/main_v2`` collections. This script
keeps the two in sync without overwriting unrelated v2 fields:

* car telemetry fields are merged by car id/name/plate;
* missing fuel rows are appended by document id;
* missing drivers are appended;
* the v2 meta document receives the current legacy revision.
"""
from __future__ import annotations

import json
import os
import re
import sys

import firebase_admin
from firebase_admin import credentials, firestore

ROOT = "gazelle_app"
LEGACY = "main_data"
V2 = "main_v2"
TELEMETRY_FIELDS = (
    "fuelLevel",
    "fuelPercent",
    "fuelTank",
    "fuelUnit",
    "fuelSensor",
    "odometer",
    "odometerSync",
)


def normalize(value: object) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", str(value or "").lower())


def doc_id(value: object, fallback: str) -> str:
    return str(value if value not in (None, "") else fallback).replace("/", "_")


def client():
    raw = (os.environ.get("FIREBASE_CREDENTIALS") or "").strip()
    if not raw:
        sys.exit("FIREBASE_CREDENTIALS is not set")
    credential = credentials.Certificate(json.loads(raw)) if raw.startswith("{") else credentials.Certificate(raw)
    try:
        firebase_admin.get_app()
    except ValueError:
        firebase_admin.initialize_app(credential)
    return firestore.client()


def main() -> None:
    db = client()
    root = db.collection(ROOT)
    legacy_ref = root.document(LEGACY)
    legacy = legacy_ref.get().to_dict() or {}
    v2_root = root.document(V2)
    cars_collection = v2_root.collection("cars")
    fuel_collection = v2_root.collection("fuel")
    drivers_collection = v2_root.collection("drivers")

    v2_cars = list(cars_collection.stream())
    by_id = {doc.id: doc for doc in v2_cars}
    by_name = {normalize((doc.to_dict() or {}).get("name")): doc for doc in v2_cars}
    by_plate = {normalize((doc.to_dict() or {}).get("plate")): doc for doc in v2_cars}
    car_updates = 0
    car_adds = 0
    batch = db.batch()
    pending = 0

    def flush() -> None:
        nonlocal batch, pending
        if pending:
            batch.commit()
            batch = db.batch()
            pending = 0

    for index, car in enumerate(legacy.get("cars") or []):
        if not isinstance(car, dict):
            continue
        target = by_id.get(doc_id(car.get("id"), "")) or by_name.get(normalize(car.get("name"))) or by_plate.get(normalize(car.get("plate")))
        payload = {key: car[key] for key in TELEMETRY_FIELDS if key in car}
        if payload.get("odometer") in (0, 0.0, None) and target is not None:
            payload.pop("odometer", None)
        if target is not None:
            if payload:
                batch.set(target.reference, payload, merge=True)
                car_updates += 1
                pending += 1
        else:
            new_id = doc_id(car.get("id"), f"car_{index}")
            payload = dict(car)
            payload["_order"] = index
            batch.set(cars_collection.document(new_id), payload)
            car_adds += 1
            pending += 1
        if pending >= 400:
            flush()

    fuel_ids = {doc.id for doc in fuel_collection.stream()}
    fuel_adds = 0
    for index, row in enumerate(legacy.get("fuelLog") or []):
        if not isinstance(row, dict):
            continue
        row_id = doc_id(row.get("id"), f"fuelLog_{index}")
        if row_id in fuel_ids:
            continue
        payload = dict(row)
        payload["_order"] = index
        batch.set(fuel_collection.document(row_id), payload)
        fuel_adds += 1
        pending += 1
        if pending >= 400:
            flush()

    driver_ids = {doc.id for doc in drivers_collection.stream()}
    driver_adds = 0
    for doc in legacy_ref.collection("drivers").stream():
        if doc.id in driver_ids:
            continue
        payload = doc.to_dict() or {}
        payload["id"] = doc.id
        batch.set(drivers_collection.document(doc.id), payload)
        driver_adds += 1
        pending += 1
        if pending >= 400:
            flush()

    flush()
    v2_root.set({"legacyRev": legacy.get("rev"), "updatedAt": firestore.SERVER_TIMESTAMP}, merge=True)
    print(
        "v2 mirror:",
        f"cars_updated={car_updates}",
        f"cars_added={car_adds}",
        f"fuel_added={fuel_adds}",
        f"drivers_added={driver_adds}",
        f"legacyRev={legacy.get('rev')}",
    )


if __name__ == "__main__":
    main()
