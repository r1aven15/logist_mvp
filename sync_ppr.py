#!/usr/bin/env python3
"""Petrol Plus (ППР) -> Firestore fuel journal sync.

Reads fuel card transactions from the Petrol Plus API and appends them to
`gazelle_app/main_data`.fuelLog, so refuels appear in the app's fuel journal.

- purchases ("Дебет") become normal card refuels (source "card", provider "ppr");
- returns ("Возврат") come with negative litres and amount so totals net out;
- the driver is resolved by card number or full name, the car by the driver's
  assignment at that moment;
- records that cannot be matched stay in the "Проверить" bucket;
- card -> driver bindings found in the data are saved to the driver cards;
- balance and card statuses are stored in `gazelle_app/ppr_state`.

Usage:
    python sync_ppr.py --probe                  # token, balance, cards, counts
    python sync_ppr.py --dry-run --days 60      # build records, no writes
    python sync_ppr.py --days 3                 # incremental sync
    python sync_ppr.py --from 2026-10-01 --to 2026-11-30
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

LOG = logging.getLogger("ppr-sync")

TOKEN_URL = os.getenv(
    "PPR_TOKEN_URL",
    "https://idp.petrolplus.ru/realms/customers/protocol/openid-connect/token",
)
API_BASE = os.getenv("PPR_API_BASE", "https://paid-api.transitcard.ru").rstrip("/")
CLIENT_ID = os.getenv("PPR_CLIENT_ID", "")
CLIENT_SECRET = os.getenv("PPR_CLIENT_SECRET", "")
DEFAULT_DAYS = int(os.getenv("PPR_SYNC_DAYS", "3"))
ENV_FILE = os.getenv("PPR_ENV_FILE", "")

APP_COLLECTION = "gazelle_app"
MAIN_DOC = "main_data"
STATE_DOC = "ppr_state"
DRIVERS_SUBCOLLECTION = "drivers"


# ---------------------------------------------------------------- credentials


def load_env_file(path: str) -> None:
    """Read KEY=VALUE pairs from a local secrets file when vars are missing."""
    if not path or not Path(path).exists():
        return
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


# ------------------------------------------------------------------- API calls


class PetrolPlus:
    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id = client_id.strip().strip('"').strip("'")
        self.client_secret = client_secret.strip().strip('"').strip("'")
        self._token = ""
        self._expires_at = 0.0

    def token(self, force: bool = False) -> str:
        if self._token and not force and time.time() < self._expires_at - 20:
            return self._token
        payload = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            }
        ).encode()
        request = urllib.request.Request(
            TOKEN_URL,
            data=payload,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            detail = error.read()[:300].decode("utf-8", "replace")
            raise RuntimeError(f"token request failed: HTTP {error.code} {detail}") from error
        self._token = data.get("access_token") or ""
        if not self._token:
            raise RuntimeError("token response has no access_token")
        self._expires_at = time.time() + float(data.get("expires_in") or 300)
        return self._token

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = API_BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(3):
            request = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {self.token()}", "Accept": "application/json"},
            )
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    body = response.read()
                return json.loads(body or b"{}")
            except urllib.error.HTTPError as error:
                if error.code == 401 and attempt == 0:
                    self.token(force=True)
                    continue
                detail = error.read()[:300].decode("utf-8", "replace")
                raise RuntimeError(f"{path}: HTTP {error.code} {detail}") from error
            except urllib.error.URLError as error:
                if attempt == 2:
                    raise
                LOG.warning("network error on %s: %s", path, error)
                time.sleep(3)
        raise RuntimeError(f"{path}: no response")

    def transactions(self, date_from: str, date_to: str) -> list[dict[str, Any]]:
        payload = self.get("/transactions", {"dateFrom": date_from, "dateTo": date_to})
        return list(payload.get("transactions") or [])

    def cards(self) -> list[dict[str, Any]]:
        return list(self.get("/cards").get("cards") or [])

    def balance(self) -> float:
        return float(self.get("/balance").get("balance") or 0)


# ------------------------------------------------------------------- matching


def norm_key(value: Any) -> str:
    return re.sub(r"[^a-zа-я0-9]", "", str(value or "").lower())


def digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def card_list(driver: dict[str, Any]) -> list[str]:
    result: list[str] = []
    for key in ("pprCards", "fuelCards", "rosneftCards"):
        raw = driver.get(key) or []
        if isinstance(raw, str):
            raw = re.split(r"[,;\n]+", raw)
        result.extend(str(item).strip() for item in raw if str(item or "").strip())
    return result


def driver_by_card(drivers: list[dict[str, Any]], card: Any) -> dict[str, Any] | None:
    value = digits(card)
    if not value:
        return None
    for driver in drivers:
        for known_raw in card_list(driver):
            known = digits(known_raw)
            if not known:
                continue
            if known == value or (len(known) >= 4 and known[-4:] == value[-4:]):
                return driver
    return None


def driver_by_name(drivers: list[dict[str, Any]], name: Any) -> dict[str, Any] | None:
    key = norm_key(name)
    if not key:
        return None
    for driver in drivers:
        if norm_key(driver.get("name")) == key:
            return driver
    parts = [part for part in re.split(r"\s+", str(name).strip()) if part]
    if len(parts) >= 2:
        surname = norm_key(parts[0])
        initial = norm_key(parts[1])[:1]
        candidates = [
            driver
            for driver in drivers
            if norm_key(driver.get("name")).startswith(surname)
            and norm_key(driver.get("name"))[len(surname) : len(surname) + 1] == initial
        ]
        if len(candidates) == 1:
            return candidates[0]
    if parts:
        surname = norm_key(parts[0])
        candidates = [d for d in drivers if norm_key(d.get("name")).startswith(surname)]
        if len(candidates) == 1:
            return candidates[0]
    return None


def normalize_dt(value: Any) -> str:
    text = str(value or "").strip().replace(" ", "T")
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", text):
        return text[:16]
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        return text + "T00:00"
    return ""


def assignment_covers(item: dict[str, Any], point: str) -> bool:
    start = normalize_dt(item.get("fromAt") or item.get("from"))
    if not start and item.get("from"):
        start = normalize_dt(str(item["from"])[:10]) or ""
    end = normalize_dt(item.get("toAt") or item.get("to"))
    if not end and item.get("to"):
        end = normalize_dt(str(item["to"])[:10])
        end = end[:11] + "23:59" if end else ""
    return bool(start) and point >= start and (not end or point <= end)


def car_for_driver(driver: dict[str, Any] | None, at: str, cars: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if not driver:
        return None
    for item in driver.get("assignments") or []:
        if isinstance(item, dict) and assignment_covers(item, at):
            car = cars.get(str(item.get("carId") or ""))
            if car:
                return car
    return cars.get(str(driver.get("carId") or ""))


# ------------------------------------------------------------------- records


def build_records(
    transactions: list[dict[str, Any]],
    drivers: list[dict[str, Any]],
    cars: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for item in transactions:
        if str(item.get("unitName") or "") != "л":
            continue
        at = normalize_dt(item.get("date")) or normalize_dt(item.get("dateReg"))
        if not at:
            continue
        amount = float(item.get("amount") or 0)
        total = float(item.get("sum") or 0)
        if not amount:
            continue
        refund = str(item.get("typeName") or "") == "Возврат"
        external_id = str(item.get("idTrans") or "").strip()
        if not external_id:
            continue
        card = str(item.get("cardNum") or "").strip()
        employee = str(item.get("employeeName") or "").strip()
        driver = driver_by_card(drivers, card) or driver_by_name(drivers, employee)
        car = car_for_driver(driver, at, cars)
        status = "confirmed" if (refund or (driver and car)) else "pending"
        station = str(item.get("posName") or "").strip()
        note = "Возврат по карте" if refund else str(item.get("warningMessage") or "").strip()
        records.append(
            {
                "id": f"ppr_{external_id}",
                "date": at[:10],
                "datetime": at,
                "card": card,
                "driverId": str((driver or {}).get("id") or ""),
                "driverName": str((driver or {}).get("name") or employee),
                "carId": str((car or {}).get("id") or ""),
                "carName": str((car or {}).get("name") or ""),
                "liters": round(amount, 2),
                "cost": round(total, 2),
                "station": station,
                "stationAddress": str(item.get("posAddress") or "").strip(),
                "pricePerLiter": float(item.get("price") or 0),
                "fuelKind": str(item.get("serviceName") or "").strip(),
                "odometer": 0,
                "glonassLiters": None,
                "source": "card",
                "provider": "ppr",
                "status": status,
                "kind": "refund" if refund else "purchase",
                "tripId": "",
                "externalId": external_id,
                "importKey": f"ppr:{external_id}",
                "note": note,
                "affectsFuel": False,
            }
        )
    records.sort(key=lambda row: (row["datetime"], row["id"]))
    return records


def card_bindings(records: list[dict[str, Any]], drivers: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Cards seen in the data, grouped by driver id (resolved by employee name)."""
    by_id = {str(driver.get("id") or ""): driver for driver in drivers}
    result: dict[str, set[str]] = {}
    for row in records:
        driver = by_id.get(row["driverId"]) or driver_by_name(drivers, row["driverName"])
        if not driver:
            continue
        known = {digits(value) for value in card_list(driver) if digits(value)}
        card = digits(row["card"])
        if card and card not in known:
            result.setdefault(str(driver.get("id")), set()).add(card)
    return {key: sorted(values) for key, values in result.items()}


# ----------------------------------------------------------------- firestore


def firestore_client() -> Any:
    import firebase_admin
    from firebase_admin import credentials, firestore

    raw = os.getenv("FIREBASE_CREDENTIALS", "")
    try:
        firebase_admin.get_app()
    except ValueError:
        if raw:
            firebase_admin.initialize_app(credentials.Certificate(json.loads(raw)))
        else:
            firebase_admin.initialize_app(credentials.Certificate(".secrets/firebase-admin.json"))
    return firestore.client()


def load_app_state(db: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    main_ref = db.collection(APP_COLLECTION).document(MAIN_DOC)
    main = main_ref.get().to_dict() or {}
    drivers = [doc.to_dict() for doc in main_ref.collection(DRIVERS_SUBCOLLECTION).stream()]
    return main, drivers


def save_records(
    db: Any,
    records: list[dict[str, Any]],
    bindings: dict[str, list[str]],
    state: dict[str, Any],
    dry_run: bool,
    reset: bool = False,
) -> dict[str, int]:
    from firebase_admin import firestore

    main_ref = db.collection(APP_COLLECTION).document(MAIN_DOC)
    transaction = db.transaction()

    @firestore.transactional
    def apply(tx: Any) -> int:
        snapshot = main_ref.get(transaction=tx)
        data = snapshot.to_dict() or {}
        log = list(data.get("fuelLog") or [])
        if reset:
            log = [row for row in log if str(row.get("provider") or "") != "ppr"]
        seen = {str(row.get("externalId") or "") for row in log}
        seen |= {str(row.get("importKey") or "") for row in log}
        fresh = [row for row in records if row["externalId"] not in seen and row["importKey"] not in seen]
        if fresh or (reset and len(log) != len(data.get("fuelLog") or [])):
            log.extend(fresh)
            tx.update(
                main_ref,
                {
                    "fuelLog": log,
                    "rev": int(data.get("rev") or 0) + 1,
                    "updatedAt": firestore.SERVER_TIMESTAMP,
                },
            )
        return len(fresh)

    added = apply(transaction) if not dry_run else len(records)
    if dry_run:
        return {"added": added}

    for driver_id, cards in bindings.items():
        ref = main_ref.collection(DRIVERS_SUBCOLLECTION).document(driver_id)
        snapshot = ref.get()
        current = snapshot.to_dict() or {}
        known = {digits(value) for value in card_list(current) if digits(value)}
        merged = list(current.get("pprCards") or [])
        merged_digits = {digits(value) for value in merged}
        for card in cards:
            if card not in known and card not in merged_digits:
                merged.append(card)
                merged_digits.add(card)
        if merged != list(current.get("pprCards") or []):
            ref.update({"pprCards": merged, "updatedAt": firestore.SERVER_TIMESTAMP})

    db.collection(APP_COLLECTION).document(STATE_DOC).set(
        {**state, "updatedAt": firestore.SERVER_TIMESTAMP}, merge=True
    )
    return {"added": added}


# ---------------------------------------------------------------------- main


def summarize(records: list[dict[str, Any]]) -> str:
    buys = [row for row in records if row["kind"] == "purchase"]
    refunds = [row for row in records if row["kind"] == "refund"]
    matched = [row for row in records if row["status"] != "pending"]
    return (
        f"purchases={len(buys)} ({sum(r['liters'] for r in buys):.1f} l, "
        f"{sum(r['cost'] for r in buys):.0f} RUB), "
        f"refunds={len(refunds)} ({sum(r['liters'] for r in refunds):.1f} l, "
        f"{sum(r['cost'] for r in refunds):.0f} RUB), "
        f"resolved={len(matched)}, pending={len(records) - len(matched)}"
    )


def describe_credential(name: str) -> str:
    value = os.getenv(name, "")
    if not value:
        return f"{name}: НЕ ЗАДАН"
    notes = [f"длина {len(value)}"]
    if value != value.strip():
        notes.append("есть пробелы/перевод строки по краям")
    if value[:1] in {"'", '"'} or value[-1:] in {"'", '"'}:
        notes.append("значение обёрнуто в кавычки")
    if re.search(r"[^A-Za-z0-9_.~-]", value):
        notes.append("есть недопустимые символы (кириллица, пробелы внутри?)")
    return f"{name}: задан, " + ", ".join(notes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Petrol Plus -> Firestore fuel sync")
    parser.add_argument("--days", type=int, default=DEFAULT_DAYS, help="days back to fetch")
    parser.add_argument("--from", dest="date_from", help="dateFrom YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", help="dateTo YYYY-MM-DD")
    parser.add_argument("--dry-run", action="store_true", help="build records, no Firestore writes")
    parser.add_argument("--probe", action="store_true", help="token, balance, cards, counts only")
    parser.add_argument("--reset", action="store_true", help="drop existing ppr rows before import")
    parser.add_argument("--check-secrets", action="store_true", help="print credential diagnostics and exit")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_env_file(ENV_FILE or str(Path(__file__).with_name(".secrets") / "ppr.env"))

    if args.check_secrets:
        print(describe_credential("PPR_CLIENT_ID"))
        print(describe_credential("PPR_CLIENT_SECRET"))
        return 0

    client_id = os.getenv("PPR_CLIENT_ID", CLIENT_ID).strip().strip('"').strip("'")
    client_secret = os.getenv("PPR_CLIENT_SECRET", CLIENT_SECRET).strip().strip('"').strip("'")
    if not client_id or not client_secret:
        LOG.error("PPR_CLIENT_ID / PPR_CLIENT_SECRET are not set")
        return 2

    today = date.today()
    date_to = args.date_to or str(today)
    date_from = args.date_from or str(today - timedelta(days=max(1, args.days)))

    api = PetrolPlus(client_id, client_secret)
    LOG.info("fetching transactions %s .. %s", date_from, date_to)
    transactions = api.transactions(date_from, date_to)
    cards = api.cards()
    balance = api.balance()
    LOG.info("transactions=%d cards=%d balance=%.2f", len(transactions), len(cards), balance)

    if args.probe:
        fuel = [t for t in transactions if str(t.get("unitName")) == "л"]
        print(json.dumps(
            {
                "dateFrom": date_from,
                "dateTo": date_to,
                "transactions": len(transactions),
                "fuelRows": len(fuel),
                "cards": [{"cardNum": c.get("cardNum"), "status": c.get("nameStatus")} for c in cards],
                "balance": balance,
                "sample": fuel[0] if fuel else None,
            },
            ensure_ascii=False,
            indent=1,
        ))
        return 0

    db = firestore_client()
    main, drivers = load_app_state(db)
    cars = {str(car.get("id") or ""): car for car in main.get("cars") or []}
    LOG.info("app: cars=%d drivers=%d fuelLog=%d", len(cars), len(drivers), len(main.get("fuelLog") or []))

    records = build_records(transactions, drivers, cars)
    bindings = card_bindings(records, drivers)
    LOG.info("built %d records: %s", len(records), summarize(records))
    for driver_id, new_cards in bindings.items():
        LOG.info("card binding -> %s: %s", driver_id, ", ".join(new_cards))

    state = {
        "balance": balance,
        "cards": [
            {
                "cardNum": str(card.get("cardNum") or ""),
                "status": card.get("nameStatus") or "",
                "idStatus": card.get("idStatus"),
            }
            for card in cards
        ],
        "clientName": next((str(t.get("clientName")) for t in transactions if t.get("clientName")), ""),
        "contractNumber": next((str(t.get("contractNumber")) for t in transactions if t.get("contractNumber")), ""),
        "lastTransactionAt": max((normalize_dt(t.get("date")) for t in transactions), default=""),
        "lastSyncFrom": date_from,
        "lastSyncTo": date_to,
        "transactionsFetched": len(transactions),
    }

    result = save_records(db, records, bindings, state, args.dry_run, args.reset)
    LOG.info("%s: added=%d of %d", "dry-run" if args.dry_run else "sync", result["added"], len(records))
    if args.dry_run:
        for row in records[:5]:
            print(json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
