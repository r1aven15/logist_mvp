import unittest

import sync_glonass


class _Snapshot:
    def __init__(self, data):
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return self._data


class _Ref:
    def __init__(self, data):
        self.data = data
        self.sets = []

    def get(self, transaction=None):
        return _Snapshot(self.data)

    def set(self, data, merge=False):
        self.sets.append((data, merge))


class _Collection:
    def __init__(self, ref):
        self.ref = ref

    def document(self, name):
        return self.ref


class _Transaction:
    def set(self, ref, data, merge=False):
        ref.set(data, merge=merge)


class _DB:
    def __init__(self, data):
        self.ref = _Ref(data)

    def collection(self, name):
        return _Collection(self.ref)

    def transaction(self):
        return _Transaction()


class _Firestore:
    @staticmethod
    def transactional(func):
        return func


class UpdateMainDataTests(unittest.TestCase):
    def test_preserves_manual_odometer_and_updates_fuel(self):
        original = {
            "cars": [
                {
                    "id": "glonass_505725",
                    "name": "Газель, о750тс124",
                    "odometer": 158363,
                    "odometerSync": {
                        "base": 158363,
                        "telemetryOdometer": 7536.15,
                        "setAt": "2026-11-24T10:45:26.260Z",
                    },
                    "fuelLevel": 10,
                },
                {"id": "other", "name": "Другая", "odometer": 1000, "fuelLevel": 5},
            ]
        }
        db = _DB(original)
        records = [
            {
                "name": "Газель, о750тс124",
                "odometer": 9438.56,
                "fuelLevel": 44.52,
            }
        ]

        updated = sync_glonass.update_main_data(db, _Firestore, records)

        self.assertEqual(updated, ["Газель, о750тс124"])
        self.assertEqual(len(db.ref.sets), 1)
        cars = db.ref.sets[0][0]["cars"]
        self.assertEqual(cars[0]["odometer"], 158363)
        self.assertEqual(cars[0]["odometerSync"]["base"], 158363)
        self.assertEqual(cars[0]["fuelLevel"], 44.52)
        self.assertEqual(cars[1]["odometer"], 1000)
        self.assertEqual(cars[1]["fuelLevel"], 5)

    def test_does_not_touch_unmatched_car(self):
        db = _DB({"cars": [{"id": "x", "name": "Другая", "odometer": 1000, "fuelLevel": 5}]})
        updated = sync_glonass.update_main_data(
            db,
            _Firestore,
            [{"name": "Газель", "odometer": 10, "fuelLevel": 20}],
        )
        self.assertEqual(updated, [])
        self.assertEqual(db.ref.sets, [])


if __name__ == "__main__":
    unittest.main()


class _MapCollection:
    def __init__(self, db):
        self.db = db

    def document(self, name):
        return self.db.anchors if name == "odometer_anchors" else self.db.main


class _MapDB:
    def __init__(self, main, anchors=None):
        self.main = _Ref(main)
        self.anchors = _Ref(anchors or {})

    def collection(self, name):
        return _MapCollection(self)

    def transaction(self):
        return _Transaction()


class CanonicalAnchorTests(unittest.TestCase):
    def test_restores_anchor_after_stale_writer(self):
        db = _MapDB(
            {"cars": [{"id": "glonass_505725", "name": "Газель", "odometer": 325, "fuelLevel": 10}]},
            {"anchors": {"glonass_505725": {"base": 158363, "telemetryOdometer": 7536.15, "setAt": "2026-12-01T15:16:50Z", "source": "repair"}}},
        )
        updated = sync_glonass.update_main_data(
            db, _Firestore, [{"name": "Газель", "odometer": 9438.56, "fuelLevel": 44.52}]
        )
        self.assertEqual(updated, ["Газель"])
        car = db.main.sets[0][0]["cars"][0]
        self.assertEqual(car["odometer"], 158363)
        self.assertEqual(car["odometerSync"]["base"], 158363)
        self.assertEqual(car["odometerSync"]["source"], "repair")
        self.assertEqual(car["fuelLevel"], 44.52)

    def test_keeps_newer_manual_anchor(self):
        db = _MapDB(
            {"cars": [{"id": "glonass_505725", "name": "Газель", "odometer": 160000,
                       "odometerSync": {"base": 160000, "source": "manual"}}]},
            {"anchors": {"glonass_505725": {"base": 158363, "source": "repair"}}},
        )
        sync_glonass.update_main_data(
            db, _Firestore, [{"name": "Газель", "odometer": 9600, "fuelLevel": 40}]
        )
        car = db.main.sets[0][0]["cars"][0]
        self.assertEqual(car["odometer"], 160000)
        self.assertEqual(car["odometerSync"]["base"], 160000)

    def test_restores_anchor_without_telemetry_record(self):
        db = _MapDB(
            {"cars": [{"id": "glonass_741947", "name": "JAC", "odometer": 540}]},
            {"anchors": {"glonass_741947": {"base": 510, "source": "repair"}}},
        )
        updated = sync_glonass.update_main_data(
            db, _Firestore, [{"name": "Другая", "odometer": 1, "fuelLevel": 2}]
        )
        self.assertEqual(updated, ["JAC"])
        car = db.main.sets[0][0]["cars"][0]
        self.assertEqual(car["odometer"], 510)
        self.assertEqual(car["odometerSync"]["base"], 510)
