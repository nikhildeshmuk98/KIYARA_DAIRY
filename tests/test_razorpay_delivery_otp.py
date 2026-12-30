from datetime import datetime, timedelta
import unittest

import app as kiyara


class RazorpayDeliveryOTPHelperTests(unittest.TestCase):

    def setUp(self):
        self.original_secret = kiyara.app.config.get("SECRET_KEY")
        kiyara.app.config["SECRET_KEY"] = "test-secret-for-unit-tests"

        self.order = {
            "id": 123,
            "user_id": 22,
            "status": "delivered",
            "payment_method": "razorpay",
            "payment_status": "paid",
        }

        self.payment = {
            "id": 456,
            "provider_payment_id": "pay_mock_123",
            "status": "captured",
        }

    def tearDown(self):
        kiyara.app.config["SECRET_KEY"] = self.original_secret

    def test_otp_hash_is_deterministic(self):
        first = kiyara._razorpay_delivery_otp_hash(
            123, 456, 22, "customer@example.com", "123456"
        )
        second = kiyara._razorpay_delivery_otp_hash(
            123, 456, 22, "CUSTOMER@example.com", "123456"
        )
        self.assertEqual(first, second)

    def test_otp_hash_changes_for_different_otp(self):
        first = kiyara._razorpay_delivery_otp_hash(
            123, 456, 22, "customer@example.com", "123456"
        )
        second = kiyara._razorpay_delivery_otp_hash(
            123, 456, 22, "customer@example.com", "654321"
        )
        self.assertNotEqual(first, second)

    def test_otp_hash_changes_for_different_payment(self):
        first = kiyara._razorpay_delivery_otp_hash(
            123, 456, 22, "customer@example.com", "123456"
        )
        second = kiyara._razorpay_delivery_otp_hash(
            123, 457, 22, "customer@example.com", "123456"
        )
        self.assertNotEqual(first, second)

    def test_eligible_delivered_paid_captured_razorpay_order(self):
        self.assertTrue(
            kiyara._razorpay_delivery_eligible(self.order, self.payment)
        )

    def test_pending_order_is_not_eligible(self):
        order = dict(self.order, status="processing")
        self.assertFalse(
            kiyara._razorpay_delivery_eligible(order, self.payment)
        )

    def test_unpaid_order_is_not_eligible(self):
        order = dict(self.order, payment_status="pending")
        self.assertFalse(
            kiyara._razorpay_delivery_eligible(order, self.payment)
        )

    def test_cod_order_is_not_eligible(self):
        order = dict(self.order, payment_method="cod")
        self.assertFalse(
            kiyara._razorpay_delivery_eligible(order, self.payment)
        )

    def test_failed_latest_payment_is_not_eligible(self):
        payment = dict(self.payment, status="failed")
        self.assertFalse(
            kiyara._razorpay_delivery_eligible(self.order, payment)
        )

    def test_missing_provider_payment_id_is_not_eligible(self):
        payment = dict(self.payment, provider_payment_id="")
        self.assertFalse(
            kiyara._razorpay_delivery_eligible(self.order, payment)
        )

    def test_missing_payment_is_not_eligible(self):
        self.assertFalse(
            kiyara._razorpay_delivery_eligible(self.order, None)
        )



from unittest.mock import patch
from datetime import datetime, timedelta, timezone
import re


class DeliveryOTPRouteFakeCursor:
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
        self.db.executed.append((self.sql, params))
        self.rowcount = 1

        if self.sql.startswith("insert into razorpay_delivery_confirmations"):
            (order_id, payment_id, user_id, requested_by,
             email, otp_hash, expires_at, sent_at) = params
            self.db.confirmation = {
                "id": 900,
                "order_id": order_id,
                "payment_id": payment_id,
                "user_id": user_id,
                "requested_by": requested_by,
                "customer_email": email,
                "otp_hash": otp_hash,
                "expires_at": expires_at,
                "sent_at": sent_at,
                "attempts": 0,
                "verified_at": None,
            }

        elif self.sql.startswith("update razorpay_delivery_confirmations"):
            row = self.db.confirmation
            if row is None:
                self.rowcount = 0
                return

            if "set attempts=%s" in self.sql:
                attempts, clear_hash, clear_expiry, row_id = params
                row["attempts"] = attempts
                if clear_hash >= 5:
                    row["otp_hash"] = None
                if clear_expiry >= 5:
                    row["expires_at"] = None

            elif "set verified_at=%s" in self.sql:
                verified_at, verified_by, row_id, expected_hash = params
                if row["verified_at"] is not None or row["otp_hash"] != expected_hash:
                    self.rowcount = 0
                else:
                    row["verified_at"] = verified_at
                    row["verified_by"] = verified_by
                    row["otp_hash"] = None
                    row["expires_at"] = None

            elif "set otp_hash=null" in self.sql:
                if len(params) == 2:
                    order_id, expected_hash = params
                    if row["order_id"] == order_id and row["otp_hash"] == expected_hash:
                        row["otp_hash"] = None
                        row["expires_at"] = None
                        row["sent_at"] = None
                else:
                    row["otp_hash"] = None
                    row["expires_at"] = None

            elif "set payment_id=%s" in self.sql:
                (payment_id, user_id, requested_by, email,
                 otp_hash, expires_at, sent_at, row_id) = params
                row.update({
                    "payment_id": payment_id,
                    "user_id": user_id,
                    "requested_by": requested_by,
                    "customer_email": email,
                    "otp_hash": otp_hash,
                    "expires_at": expires_at,
                    "sent_at": sent_at,
                    "attempts": 0,
                })

    def fetchone(self):
        if "from orders" in self.sql:
            return dict(self.db.order) if self.db.order else None
        if "from payments" in self.sql:
            return dict(self.db.payment) if self.db.payment else None
        if "from razorpay_delivery_confirmations" in self.sql:
            return dict(self.db.confirmation) if self.db.confirmation else None
        return None


class DeliveryOTPRouteFakeDB:
    def __init__(self, confirmation=None):
        self.order = {
            "id": 123,
            "user_id": 22,
            "order_number": "KYR-ROUTE-123",
            "status": "delivered",
            "payment_method": "razorpay",
            "payment_status": "paid",
            "email": "customer@example.com",
            "full_name": "Test Customer",
        }
        self.payment = {
            "id": 456,
            "provider_payment_id": "pay_mock_123",
            "status": "captured",
        }
        self.confirmation = confirmation
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return DeliveryOTPRouteFakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def count_sql(self, fragment):
        return sum(fragment in sql for sql, _ in self.executed)


class RazorpayDeliveryOTPRouteTests(unittest.TestCase):
    def setUp(self):
        self.old_secret = kiyara.app.config.get("SECRET_KEY")
        self.old_testing = kiyara.app.config.get("TESTING")
        kiyara.app.config["SECRET_KEY"] = "route-test-secret"
        kiyara.app.config["TESTING"] = True

    def tearDown(self):
        kiyara.app.config["SECRET_KEY"] = self.old_secret
        kiyara.app.config["TESTING"] = self.old_testing

    def run_request_route(self, db, email_mock):
        with kiyara.app.test_request_context(
            "/admin/orders/123/request-razorpay-delivery-otp",
            method="POST",
        ):
            kiyara.g.user = {"id": 7, "role": "admin"}
            with (
                patch.object(kiyara, "get_db", return_value=db),
                patch.object(kiyara.secrets, "randbelow", return_value=123456),
                patch.object(kiyara, "_send_razorpay_delivery_email", email_mock),
            ):
                response = kiyara.admin_request_razorpay_delivery_otp(123)
        return response

    def run_verify_route(self, db, otp, email_mock):
        with kiyara.app.test_request_context(
            "/admin/orders/123/verify-razorpay-delivery-otp",
            method="POST",
            data={"otp": otp},
        ):
            kiyara.g.user = {"id": 7, "role": "admin"}
            with (
                patch.object(kiyara, "get_db", return_value=db),
                patch.object(kiyara, "_send_razorpay_delivery_email", email_mock),
            ):
                response = kiyara.admin_verify_razorpay_delivery_otp(123)
        return response

    def make_confirmation(self, otp="123456", attempts=0, expires_minutes=5):
        expires = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=expires_minutes)
        return {
            "id": 900,
            "order_id": 123,
            "payment_id": 456,
            "user_id": 22,
            "customer_email": "customer@example.com",
            "otp_hash": kiyara._razorpay_delivery_otp_hash(
                123, 456, 22, "customer@example.com", otp
            ),
            "expires_at": expires,
            "sent_at": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=2),
            "attempts": attempts,
            "verified_at": None,
        }

    def test_request_route_commits_otp_before_mock_email(self):
        db = DeliveryOTPRouteFakeDB()
        sent = []

        def fake_email(email, subject, body):
            self.assertGreaterEqual(db.commits, 1)
            sent.append((email, subject, body))

        response = self.run_request_route(db, fake_email)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "customer@example.com")
        self.assertIn("123456", sent[0][2])
        self.assertIsNotNone(db.confirmation["otp_hash"])
        self.assertEqual(db.confirmation["attempts"], 0)
        self.assertGreaterEqual(db.commits, 1)

    def test_request_route_invalidates_otp_when_email_fails(self):
        db = DeliveryOTPRouteFakeDB()

        def failed_email(*args):
            raise RuntimeError("Mock email failure")

        response = self.run_request_route(db, failed_email)

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.confirmation["otp_hash"])
        self.assertIsNone(db.confirmation["expires_at"])
        self.assertIsNone(db.confirmation["sent_at"])
        self.assertGreaterEqual(db.commits, 2)

    def test_verify_route_persists_confirmation_before_customer_email(self):
        db = DeliveryOTPRouteFakeDB(self.make_confirmation())
        sent = []

        def fake_email(email, subject, body):
            self.assertGreaterEqual(db.commits, 1)
            self.assertIsNotNone(db.confirmation["verified_at"])
            sent.append((email, subject, body))

        response = self.run_verify_route(db, "123456", fake_email)

        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(db.confirmation["verified_at"])
        self.assertEqual(db.confirmation["verified_by"], 7)
        self.assertIsNone(db.confirmation["otp_hash"])
        self.assertIsNone(db.confirmation["expires_at"])
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "customer@example.com")
        self.assertIn("confirmed", sent[0][1].lower())

    def test_wrong_otp_increments_attempts_and_does_not_send_email(self):
        db = DeliveryOTPRouteFakeDB(self.make_confirmation())
        email_mock = patch.object(kiyara, "_send_razorpay_delivery_email")

        with email_mock as mocked:
            response = self.run_verify_route(db, "999999", mocked)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.confirmation["attempts"], 1)
        self.assertIsNone(db.confirmation["verified_at"])
        mocked.assert_not_called()

    def test_expired_otp_is_invalidated(self):
        db = DeliveryOTPRouteFakeDB(self.make_confirmation(expires_minutes=-1))
        email_mock = patch.object(kiyara, "_send_razorpay_delivery_email")

        with email_mock as mocked:
            response = self.run_verify_route(db, "123456", mocked)

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(db.confirmation["otp_hash"])
        self.assertIsNone(db.confirmation["expires_at"])
        mocked.assert_not_called()

    def test_confirmation_remains_saved_if_confirmation_email_fails(self):
        db = DeliveryOTPRouteFakeDB(self.make_confirmation())

        def failed_email(*args):
            raise RuntimeError("Mock confirmation email failure")

        response = self.run_verify_route(db, "123456", failed_email)

        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(db.confirmation["verified_at"])
        self.assertIsNone(db.confirmation["otp_hash"])
        self.assertGreaterEqual(db.commits, 1)

    def test_confirmation_without_active_otp_cannot_be_reused(self):
        confirmation = self.make_confirmation()
        confirmation["verified_at"] = datetime.now(timezone.utc).replace(tzinfo=None)
        confirmation["otp_hash"] = None
        db = DeliveryOTPRouteFakeDB(confirmation)

        with patch.object(kiyara, "_send_razorpay_delivery_email") as mocked:
            response = self.run_verify_route(db, "123456", mocked)

        self.assertEqual(response.status_code, 302)
        mocked.assert_not_called()


if __name__ == "__main__":
    unittest.main()
