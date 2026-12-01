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
