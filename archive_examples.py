import json
import unittest

from tests.fixture import WorkbenchTestCase


def stage_flexible_pair(client):
    x = client.prepare("flex-x", "L2", "R2")
    y = client.prepare("flex-y", "L2", "R1")
    for proof, sample, face, register in (
        (x, "FA", "L2", "A"),
        (x, "BX-A", "R2", "A"),
        (x, "FB", "L2", "B"),
        (x, "BX-B", "R2", "B"),
        (y, "BY-A", "R1", "A"),
    ):
        result = client.trial(proof, sample, face, register)
        client.assertTrue(result["result"]["passed"], result)
    return {"X": x, "Y": y}


def stage_shortage(client):
    table = "ARCHIVE-FLAT"
    client.post("/register-tables", table_id=table, steps=[
        {"register_id": "A", "front_offset_mm": 0, "back_offset_mm": 0},
    ])
    x = client.prepare("loss-x", "L2", "R2", table=table)
    y = client.prepare("loss-y", "L2", "R1", table=table)
    z = client.prepare("loss-z", "L1", "R2", table=table)
    for proof, sample, face in (
        (x, "F1-1", "L2"),
        (x, "F1-2", "L2"),
        (x, "R1-1", "R2"),
        (x, "R1-2", "R2"),
        (y, "R2-1", "R1"),
        (z, "F2-1", "L1"),
    ):
        result = client.trial(proof, sample, face)
        client.assertTrue(result["result"]["passed"], result)
    return {"X": x, "Y": y, "Z": z}


class ArchiveInputExamples(WorkbenchTestCase):
    def test_ordinary_receipts_share_one_front_sample(self):
        proofs = stage_flexible_pair(self)
        orders = {label: self.release(proof, "ordinary-" + label)["order"]
                  for label, proof in proofs.items()}
        for label, back in (("X", "BX-A"), ("Y", "BY-A")):
            result = self.start_print(orders[label], confirmation="mount-" + label)
            self.assertEqual("started", result["status"], result)
            receipt = result["receipt"]
            self.assertEqual(("A", "FA", back), (receipt["register_id"],
                             receipt["front_trial_id"], receipt["back_trial_id"]))
            print(json.dumps({"ordinary_order": label, "receipt": receipt}, sort_keys=True))

    def test_ordinary_orders_still_recheck_individually_after_loss(self):
        proofs = stage_shortage(self)
        orders = {label: self.release(proof, "ordinary-" + label)["order"]["order_id"]
                  for label, proof in proofs.items()}
        for sample in ("F1-2", "R1-2"):
            self.void(sample)
            self.assertEqual(sample, self.get("/trial", sample)["void"]["trial_id"])
        statuses = {label: self.get("/receipt", order_id)["status"]
                    for label, order_id in orders.items()}
        self.assertEqual({"X": "released", "Y": "released", "Z": "released"}, statuses)
        print(json.dumps({"ordinary_after_loss": statuses}, sort_keys=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)
