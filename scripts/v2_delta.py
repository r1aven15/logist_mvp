#!/usr/bin/env python3
"""Add missing v1 main_data records to the v2 Firestore collections.

Uses the FIREBASE_CREDENTIALS repository secret in GitHub Actions. It never
deletes or overwrites existing v2 documents: only IDs absent from v2 are added.
"""
import json
import os
import sys

import firebase_admin
from firebase_admin import credentials, firestore

ROOT = "gazelle_app"
LEGACY = "main_data"
V2 = "main_v2"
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


def credential():
    raw = (os.environ.get("FIREBASE_CREDENTIALS") or "").strip()
    if not raw:
        sys.exit("FIREBASE_CREDENTIALS is not set")
    if raw.startswith("{"):
        return credentials.Certificate(json.loads(raw))
    return credentials.Certificate(raw)


def doc_id(item, key, index):
    value = item.get("id") if isinstance(item, dict) else None
    return str(value if value not in (None, "") else f"{key}_{index}").replace("/", "_")


def main():
    firebase_admin.initialize_app(credential())
    db = firestore.client()
    root = db.collection(ROOT)
    legacy_ref = root.document(LEGACY)
    legacy = legacy_ref.get().to_dict() or {}
    v2_root = root.document(V2)
    added = {}
    for key, collection_name in COLLECTIONS.items():
        items = legacy.get(key) or []
        if not isinstance(items, list):
            items = []
        collection_ref = v2_root.collection(collection_name)
        existing = {doc.id for doc in collection_ref.stream()}
        missing = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            item_id = doc_id(item, key, index)
            if item_id not in existing:
                missing.append((item_id, item, index))
        for start in range(0, len(missing), 400):
            batch = db.batch()
            for item_id, item, index in missing[start:start + 400]:
                payload = dict(item)
                payload["_order"] = index
                batch.set(collection_ref.document(item_id), payload)
            batch.commit()
        added[key] = len(missing)
        print(f"{key}: v1={len(items)} v2={len(existing)} added={len(missing)}")

    legacy_drivers = list(legacy_ref.collection("drivers").stream())
    v2_drivers_ref = v2_root.collection("drivers")
    existing_drivers = {doc.id for doc in v2_drivers_ref.stream()}
    missing_drivers = []
    for doc in legacy_drivers:
        if doc.id not in existing_drivers:
            payload = doc.to_dict() or {}
            payload["id"] = doc.id
            missing_drivers.append((doc.id, payload))
    for start in range(0, len(missing_drivers), 400):
        batch = db.batch()
        for item_id, payload in missing_drivers[start:start + 400]:
            batch.set(v2_drivers_ref.document(item_id), payload)
        batch.commit()
    print(f"drivers: v1={len(legacy_drivers)} v2={len(existing_drivers)} added={len(missing_drivers)}")

    legacy_rev = legacy.get("rev")
    v2_root.set({"legacyRev": legacy_rev, "updatedAt": firestore.SERVER_TIMESTAMP}, merge=True)
    print(f"meta legacyRev={legacy_rev} updated")
    print("delta done", json.dumps(added, ensure_ascii=False))


if __name__ == "__main__":
    main()
