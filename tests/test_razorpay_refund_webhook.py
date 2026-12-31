import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

import app as kiyara


SECRET = "mock_webhook_secret_123"


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self.sql = ""
        self.params = ()
        self.rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=()):
        self.sql = " ".join(sql.split()).lower()
        self.params = params

        if self.db.fail_sql and self.db.fail_sql in self.sql:
            raise RuntimeError("Mock database failure")

        self.db.executed.append((self.sql, params))

        if "insert ignore into razorpay_webhook_events" in self.sql:
            self.rowcount = 0 if self.db.duplicate else 1
        else:
            self.rowcount = 1

    def fetchone(self):
        if "from payments" in self.sql:
            return self.db.payment

        if "from razorpay_refunds" in self.sql:
            return self.db.refund

        if "from orders" in self.sql:
            return self.db.order

        return None

    def fetchall(self):
        return []


class FakeDB:
    def __init__(self, refund=None, duplicate=False, fail_sql=None):
        self.payment = {
            "id": 456
        }

        self.order = {
            "user_id": 789
        }

        self.refund = refund or {
            "id": 9001,
            "order_id": 123,
            "payment_id": 456,
            "requested_amount": "25.00",
            "currency": "INR",
            "status": "processing",
            "gateway_refund_id": "rfnd_mock_123",
            "failure_reason": None,
        }

        self.duplicate = duplicate
        self.fail_sql = fail_sql
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def count_sql(self, value):
        return sum(value in sql for sql, _ in self.executed)

    def matching_params(self, value):
        return [
            params for sql, params in self.executed
            if value in sql
        ]


class RazorpayRefundWebhookTests(unittest.TestCase):

    def setUp(self):
        self.db = FakeDB()

        self.payload = {
            "event": "refund.processed",
            "payload": {
                "refund": {
                    "entity": {
                        "id": "rfnd_mock_123",
                        "payment_id": "pay_mock_123",
                        "status": "processed",
                        "amount": 2500,
                        "currency": "INR",
                    }
                }
            }
        }

    def send_webhook(self, payload=None, event_id="evt_mock_123",
                     signature_override=None, raw_body=None):

        if raw_body is None:
            raw_body = json.dumps(
                payload if payload is not None else self.payload,
                separators=(",", ":")
            ).encode("utf-8")

        signature = hmac.new(
            SECRET.encode("utf-8"),
            raw_body,
            hashlib.sha256
        ).hexdigest()

        if signature_override is not None:
            signature = signature_override

        with patch.object(
            kiyara, "RAZORPAY_WEBHOOK_SECRET", SECRET
        ), patch.object(
            kiyara, "get_db", return_value=self.db
        ) as db_mock:

            response = kiyara.app.test_client().post(
                "/webhooks/razorpay/refunds",
                data=raw_body,
                content_type="application/json",
                headers={
                    "X-Razorpay-Signature": signature,
                    "x-razorpay-event-id": event_id,
                }
            )

        return response, db_mock

    def test_valid_processed_refund(self):
        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.db.rollbacks, 0)

        self.assertEqual(
            self.db.count_sql("update payments"),
            1
        )

        self.assertEqual(
            self.db.count_sql("update orders"),
            1
        )

        update = self.db.matching_params(
            "update razorpay_refunds"
        )

        self.assertEqual(update[0][0], "processed")
        self.assertEqual(
            self.db.count_sql("insert into notifications"),
            1
        )

    def test_valid_failed_refund(self):
        self.payload["event"] = "refund.failed"
        self.payload["payload"]["refund"]["entity"].update({
            "status": "failed",
            "error_description": "Mock gateway failure",
        })

        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 200)

        update = self.db.matching_params(
            "update razorpay_refunds"
        )

        self.assertEqual(update[0][0], "failed")
        self.assertEqual(update[0][4], "Mock gateway failure")
        self.assertEqual(
            self.db.count_sql("insert into notifications"),
            1
        )

        self.assertEqual(self.db.count_sql("update payments"), 0)
        self.assertEqual(self.db.count_sql("update orders"), 0)

    def test_duplicate_event_is_not_processed_again(self):
        self.db.duplicate = True

        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Duplicate", response.data)

        self.assertEqual(self.db.commits, 1)
        self.assertEqual(self.db.count_sql("from payments"), 0)
        self.assertEqual(
            self.db.count_sql("update razorpay_refunds"),
            0
        )

    def test_invalid_signature_is_rejected(self):
        response, db_mock = self.send_webhook(
            signature_override="invalid_signature"
        )

        self.assertEqual(response.status_code, 400)
        db_mock.assert_not_called()

        self.assertEqual(self.db.commits, 0)
        self.assertEqual(self.db.rollbacks, 0)

    def test_missing_webhook_secret_is_rejected(self):
        with patch.object(
            kiyara, "RAZORPAY_WEBHOOK_SECRET", ""
        ), patch.object(
            kiyara, "get_db", return_value=self.db
        ) as db_mock:

            response = kiyara.app.test_client().post(
                "/webhooks/razorpay/refunds",
                data=b"{}",
                content_type="application/json"
            )

        self.assertEqual(response.status_code, 503)
        db_mock.assert_not_called()

    def test_invalid_json_is_rejected(self):
        response, db_mock = self.send_webhook(
            raw_body=b"{invalid-json"
        )

        self.assertEqual(response.status_code, 400)
        db_mock.assert_not_called()

    def test_amount_mismatch_requires_manual_review(self):
        self.payload["payload"]["refund"]["entity"]["amount"] = 2000

        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 200)

        updates = self.db.matching_params(
            "update razorpay_refunds"
        )

        self.assertEqual(updates[-1][0], (
            "Gateway refund amount or currency does not match "
            "the requested full refund."
        ))

        self.assertEqual(self.db.count_sql("update payments"), 0)
        self.assertEqual(self.db.count_sql("update orders"), 0)
        self.assertEqual(
            self.db.count_sql("insert into notifications"),
            0
        )

    def test_currency_mismatch_requires_manual_review(self):
        self.payload["payload"]["refund"]["entity"]["currency"] = "USD"

        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 200)

        self.assertEqual(
            self.db.count_sql("update payments"),
            0
        )

        self.assertEqual(
            self.db.count_sql("update orders"),
            0
        )

        updates = self.db.matching_params(
            "update razorpay_refunds"
        )

        self.assertEqual(updates[-1][0], (
            "Gateway refund amount or currency does not match "
            "the requested full refund."
        ))

    def test_delayed_failed_event_cannot_reverse_processed_refund(self):
        self.db.refund["status"] = "processed"

        self.payload["event"] = "refund.failed"
        self.payload["payload"]["refund"]["entity"].update({
            "status": "failed",
            "error_description": "Delayed failure event",
        })

        response, _ = self.send_webhook(
            event_id="evt_delayed_failure"
        )

        self.assertEqual(response.status_code, 200)

        updates = self.db.matching_params(
            "update razorpay_refunds"
        )

        self.assertEqual(updates[0][0], "processed")
        self.assertIsNone(updates[0][4])

        self.assertEqual(self.db.count_sql("update payments"), 0)
        self.assertEqual(self.db.count_sql("update orders"), 0)

    def test_database_failure_rolls_back(self):
        self.db.fail_sql = "from payments"

        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 500)
        self.assertGreaterEqual(self.db.rollbacks, 1)
        self.assertEqual(self.db.commits, 0)

    def test_refund_id_mismatch_requires_review(self):
        self.db.refund["gateway_refund_id"] = "rfnd_different"

        response, _ = self.send_webhook()

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"manual review", response.data)

        updates = self.db.matching_params(
            "update razorpay_refunds"
        )

        self.assertEqual(updates[0][0], "Gateway refund ID does not match the stored refund.")

        self.assertEqual(self.db.count_sql("update payments"), 0)
        self.assertEqual(self.db.count_sql("update orders"), 0)
        self.assertEqual(
            self.db.count_sql("insert into notifications"),
            0
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

