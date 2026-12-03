#!/usr/bin/env python3
"""Copy the legacy gazelle_app/main_data document into small Firestore collections.

The legacy document is never modified. A cloud backup of it is created before
the copy. The script is intentionally idempotent: if the v2 meta document
already exists it refuses to run unless --force is supplied.
"""
import argparse
import json
import sys
from datetime import datetime, timezone

import firebase_admin
from firebase_admin import credentials, firestore

PROJECT = "gazzele-to"
ROOT = "gazelle_app"
LEGACY_DOC = "main_data"
META_DOC = "main_v2"
BACKUP_DOC = "main_data_backup_2026_12_03"
COLLECTIONS = {
    "cars": "cars",
    "trips": "trips",
    "fuelLog": "fuel",
    "expenses": "expenses",
    "parts": "parts",
    "toRecords": "service",
    "log": "log",
    "contractors": "contractors",
    "warehouse": "warehouse",
    "snapshots": "snapshots",
    "trash": "trash",
}
SCALARS = [
    "company", "organizations", "taxSystem", "taxEmployees", "taxContrib",
    "ndsRate", "isNdsPayer", "reminderKm", "reminderDays",
    "notificationsEnabled", "theme", "weeklyDriverRate",
]
REPORT = "data/migration-v2-report.json"


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="overwrite an existing v2 snapshot")
    parser.add_argument("--credentials", default=".secrets/firebase-admin.json")
    args = parser.parse_args()

    firebase_admin.initialize_app(credentials.Certificate(args.credentials))
    db = firestore.client()
    root = db.collection(ROOT)
    legacy_ref = root.document(LEGACY_DOC)
    meta_ref = root.document(META_DOC)
    data_root = meta_ref
    legacy = legacy_ref.get()
    if not legacy.exists:
        sys.exit("legacy main_data does not exist")

    if meta_ref.get().exists and not args.force:
        sys.exit("v2 meta already exists; refusing to overwrite without --force")

    data = clean(legacy.to_dict())
    rev = data.get("rev")
    migrated_at = datetime.now(timezone.utc).isoformat()

    # Full cloud backup of the legacy document before anything else.
    root.document(BACKUP_DOC).set({
        "source": LEGACY_DOC,
        "sourceRev": rev,
        "createdAt": migrated_at,
        "data": data,
    })

    counts = {}
    for source_key, collection_name in COLLECTIONS.items():
        items = data.get(source_key) or []
        if not isinstance(items, list):
            items = []
        collection_ref = data_root.collection(collection_name)
        for index in range(0, len(items), 400):
            batch = db.batch()
            for order, item in enumerate(items[index:index + 400], start=index):
                if not isinstance(item, dict):
                    continue
                doc_id = str(item.get("id") or f"{source_key}_{order}")
                doc_id = doc_id.replace("/", "_")
                payload = dict(item)
                payload["_order"] = order
                batch.set(collection_ref.document(doc_id), payload)
            batch.commit()
        counts[source_key] = len(items)

    # Drivers live in a subcollection today; copy them to the v2 root collection.
    drivers = []
    for snap in legacy_ref.collection("drivers").stream():
        item = clean(snap.to_dict())
        item["id"] = snap.id
        drivers.append(item)
    for index in range(0, len(drivers), 400):
        batch = db.batch()
        for item in drivers[index:index + 400]:
            batch.set(data_root.collection("drivers").document(str(item["id"])), item)
        batch.commit()
    counts["drivers"] = len(drivers)

    meta = {key: data.get(key) for key in SCALARS if key in data}
    meta.update({
        "schemaVersion": 2,
        "source": LEGACY_DOC,
        "legacyRev": rev,
        "migratedAt": migrated_at,
        "collections": COLLECTIONS,
    })
    meta_ref.set(meta)

    # Verification: counts and money/litre totals.
    def total(items, field):
        return sum(float(item.get(field) or 0) for item in items if isinstance(item, dict))

    fuel = data.get("fuelLog") or []
    trips = data.get("trips") or []
    report = {
        "migratedAt": migrated_at,
        "legacyRev": rev,
        "counts": counts,
        "totals": {
            "fuelCost": total(fuel, "cost"),
            "fuelLiters": total(fuel, "liters"),
            "tripRevenue": total(trips, "revenue"),
        },
        "backupDoc": BACKUP_DOC,
        "metaDoc": META_DOC,
    }
    with open(REPORT, "w", encoding="utf-8") as handle:
        json.dump(report, handle, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
