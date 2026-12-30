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


if __name__ == "__main__":
    unittest.main()
