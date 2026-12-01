#!/usr/bin/env python3
"""One-off repair for GLONASS odometer overwrites.

The old GLONASS sync wrote the raw telemetry odometer into
`gazelle_app/main_data.cars[].odometer`. That value is not the driver's real
speedometer base, so the app showed only the telemetry mileage.

This tool rebuilds `odometer` + `odometerSync` for matched cars. Pass the known
real base and the telemetry value at the time that base was entered:

    python3 crm/repair_odometer.py --dry-run \
      --base 505725=158363 --anchor 505725=7536.15 \
      --base 621945=63203 --anchor 621945=63203.1

Without an explicit --base, it uses the car's current odometer when that value
is not below the telemetry, otherwise the current telemetry odometer. Without an
explicit --anchor, it uses the current telemetry odometer.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import firebase_admin
from firebase_admin import credentials, firestore


def parse_pairs(values: list[str]) -> dict[str, float]:
    result: dict[str, float] = {}
    for value in values:
        key, _, raw = value.partition("=")
        try:
            result[key.strip()] = float(raw)
        except ValueError:
            continue
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Repair car odometer bases after GLONASS overwrite")
    parser.add_argument("--apply", action="store_true", help="write changes; default is dry-run")
    parser.add_argument("--dry-run", action="store_true", help="show changes only; this is the default")
    parser.add_argument("--base", action="append", default=[], help="vehicleId=real odometer base")
    parser.add_argument("--anchor", action="append", default=[], help="vehicleId=telemetry odometer at the base")
    parser.add_argument("--backup", default="", help="path for the pre-repair JSON backup")
    args = parser.parse_args()

    base_by_id = parse_pairs(args.base)
    anchor_by_id = parse_pairs(args.anchor)
    credentials_path = os.getenv("FIREBASE_CREDENTIALS", ".secrets/firebase-admin.json")
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate(credentials_path))
    db = firestore.client()
    ref = db.collection("gazelle_app").document("main_data")
    snapshot = ref.get()
    if not snapshot.exists:
        raise SystemExit("gazelle_app/main_data does not exist")
    data = snapshot.to_dict() or {}
    cars = data.get("cars")
    if not isinstance(cars, list):
        raise SystemExit("main_data.cars is not an array")

    telemetry: dict[str, dict[str, Any]] = {}
    for doc in db.collection("glonass_vehicles").stream():
        record = doc.to_dict() or {}
        telemetry[doc.id] = record
        if record.get("vehicleId") is not None:
            telemetry[str(record["vehicleId"])] = record

    backup_path = Path(args.backup or f"backup/main_data-before-odometer-repair-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json")
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    backup_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    changes = []
    for car in cars:
        if not isinstance(car, dict):
            continue
        car_id = str(car.get("id") or "")
        vehicle_id = car_id.removeprefix("glonass_")
        tel = telemetry.get(car_id) or telemetry.get(vehicle_id) or {}
        current = float(car.get("odometer") or 0)
        tel_value = float(tel.get("odometer") or 0) if tel.get("odometer") is not None else None

        base = base_by_id.get(vehicle_id)
        if base is None and tel_value is not None:
            base = current if current >= tel_value else tel_value
        if base is None:
            base = current
        anchor = anchor_by_id.get(vehicle_id)
        if anchor is None and tel_value is not None:
            anchor = tel_value
        if anchor is None:
            sync = car.get("odometerSync") or {}
            anchor = sync.get("telemetryOdometer")
        if base <= 0:
            continue

        before = {"odometer": car.get("odometer"), "odometerSync": car.get("odometerSync")}
        car["odometer"] = round(base, 2)
        if anchor is not None:
            car["odometerSync"] = {
                "base": round(base, 2),
                "telemetryOdometer": round(float(anchor), 2),
                "setAt": now,
                "source": "repair",
            }
        log = list(car.get("odometerLog") or [])
        log.append({"at": now, "action": "repair", "base": round(base, 2), "telemetryOdometer": anchor})
        car["odometerLog"] = log[-20:]
        changes.append({"id": car_id, "name": car.get("name"), "before": before, "after": {"odometer": car["odometer"], "odometerSync": car.get("odometerSync")}})

    print(json.dumps({"backup": str(backup_path), "changes": changes}, ensure_ascii=False, indent=2, default=str))
    if not args.apply:
        print("Dry run: Firestore was not changed. Re-run with --apply.")
        return 0

    @firestore.transactional
    def apply(transaction: Any) -> None:
        fresh = ref.get(transaction=transaction)
        fresh_data = fresh.to_dict() or {}
        fresh_cars = fresh_data.get("cars")
        if not isinstance(fresh_cars, list):
            raise RuntimeError("main_data.cars disappeared")
        fresh_by_id = {str(item.get("id") or ""): item for item in fresh_cars if isinstance(item, dict)}
        for change in changes:
            target = fresh_by_id.get(change["id"])
            if target is None:
                continue
            target["odometer"] = change["after"]["odometer"]
            target["odometerSync"] = change["after"]["odometerSync"]
            log = list(target.get("odometerLog") or [])
            log.append({"at": now, "action": "repair", "base": change["after"]["odometer"], "telemetryOdometer": (change["after"]["odometerSync"] or {}).get("telemetryOdometer")})
            target["odometerLog"] = log[-20:]
        transaction.set(ref, {"cars": fresh_cars}, merge=True)

    apply(db.transaction())
    anchors_ref = db.collection("gazelle_app").document("odometer_anchors")
    existing = anchors_ref.get().to_dict() or {}
    anchors = existing.get("anchors") if isinstance(existing.get("anchors"), dict) else {}
    for change in changes:
        sync = change["after"].get("odometerSync")
        if sync and sync.get("base") is not None:
            anchors[change["id"]] = sync
    anchors_ref.set({"anchors": anchors, "updatedAt": now}, merge=True)
    print("Repair written to Firestore (main_data + odometer_anchors).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
