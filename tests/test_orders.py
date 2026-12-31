
import unittest
from unittest.mock import patch
import app as kiyara


class FakeCursor:
    def __init__(self, db):
        self.db = db
        self.sql = ""
        self.params = ()
        self.rowcount = 1
        self.lastrowid = 9001

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=()):
        self.sql = " ".join(sql.split()).lower()
        self.params = params
        self.db.executed.append((self.sql, params))
        self.rowcount = 1

    def fetchone(self):
        if "from orders" in self.sql and "for update" in self.sql:
            return self.db.locked_order

        if "from payments" in self.sql:
            return self.db.payment

        if "from razorpay_refunds" in self.sql:
            return self.db.existing_refund

        return None

    def fetchall(self):
        if "from order_items" in self.sql:
            return [{"product_id": 55, "quantity": 1}]
        return []


class FakeDB:
    def __init__(self, order, payment=None, existing_refund=None):
        self.locked_order = order
        self.payment = payment
        self.existing_refund = existing_refund
        self.executed = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def count_sql(self, text):
        return sum(text in sql for sql, _ in self.executed)


class AdminCancellationMockTests(unittest.TestCase):

    def setUp(self):
        self.order = {
            "id": 123,
            "user_id": 22,
            "order_number": "KYR-MOCK-123",
            "status": "confirmed",
            "payment_method": "razorpay",
            "payment_status": "paid",
        }

        self.payment = {
            "id": 456,
            "provider_payment_id": "pay_mock_123",
            "amount": "25.00",
            "currency": "INR",
            "status": "captured",
        }

    def run_route(self, db, new_status="cancelled", query_results=None):
        if query_results is None:
            query_results = [self.order, None]

        with kiyara.app.test_request_context(
            "/admin/orders/123/status",
            method="POST",
            data={"status": new_status}
        ):
            kiyara.g.user = {
                "id": 7,
                "role": "admin",
                "full_name": "Mock Admin",
            }

            with (
                patch.object(kiyara, "get_db", return_value=db),
                patch.object(
                    kiyara, "query_one", side_effect=query_results
                ),
                patch.object(kiyara, "query_all", return_value=[]),
                patch.object(
                    kiyara, "_build_order_invoice_pdf",
                    side_effect=RuntimeError("Mock email path blocked")
                ),
                patch.object(
                    kiyara, "_submit_razorpay_refund", return_value=True
                ) as refund_mock,
            ):
                response = kiyara.admin_update_order_status(123)

        return response, refund_mock

    def test_captured_razorpay_creates_full_refund(self):
        db = FakeDB(self.order, payment=self.payment)

        with kiyara.app.test_request_context(
            "/admin/orders/123/status",
            method="POST",
            data={"status": "cancelled"}
        ):
            kiyara.g.user = {"id": 7, "role": "admin"}

            with (
                patch.object(kiyara, "get_db", return_value=db),
                patch.object(
                    kiyara, "query_one",
                    side_effect=[self.order, None]
                ),
                patch.object(kiyara, "query_all", return_value=[]),
                patch.object(
                    kiyara, "_build_order_invoice_pdf",
                    side_effect=RuntimeError("Mock email blocked")
                ),
                patch.object(
                    kiyara, "_submit_razorpay_refund",
                    side_effect=lambda refund_id: (
                        self.assertGreater(db.commits, 0) or True
                    )
                ) as refund_mock,
            ):
                response = kiyara.admin_update_order_status(123)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 1)
        self.assertEqual(db.count_sql("update products"), 1)
        self.assertEqual(db.count_sql("update orders"), 1)
        refund_mock.assert_called_once_with(9001)
        self.assertGreaterEqual(db.commits, 1)

    def test_uncaptured_payment_blocks_cancellation(self):
        db = FakeDB(self.order, payment=None)

        response, refund_mock = self.run_route(
            db,
            query_results=[self.order]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 0)
        self.assertEqual(db.count_sql("update orders"), 0)
        self.assertEqual(db.count_sql("update products"), 0)
        refund_mock.assert_not_called()
        self.assertGreaterEqual(db.rollbacks, 1)

    def test_cod_cancellation_does_not_submit_refund(self):
        cod_order = dict(self.order)
        cod_order["payment_method"] = "cod"
        cod_order["payment_status"] = "pending"

        db = FakeDB(cod_order)

        response, refund_mock = self.run_route(
            db,
            query_results=[cod_order, None]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 0)
        self.assertEqual(db.count_sql("update orders"), 1)
        self.assertEqual(db.count_sql("update products"), 1)
        refund_mock.assert_not_called()
        self.assertGreaterEqual(db.commits, 1)


    def test_duplicate_refund_is_blocked(self):
        db = FakeDB(
            self.order,
            payment=self.payment,
            existing_refund={"id": 77}
        )

        response, refund_mock = self.run_route(
            db, query_results=[self.order]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 0)
        self.assertEqual(db.count_sql("update orders"), 0)
        self.assertEqual(db.count_sql("update products"), 0)
        refund_mock.assert_not_called()

    def test_uncaptured_payment_status_is_blocked(self):
        payment = dict(self.payment)
        payment["status"] = "authorized"
        db = FakeDB(self.order, payment=payment)

        response, refund_mock = self.run_route(
            db, query_results=[self.order]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 0)
        self.assertEqual(db.count_sql("update orders"), 0)
        self.assertEqual(db.count_sql("update products"), 0)
        refund_mock.assert_not_called()
        self.assertGreaterEqual(db.rollbacks, 1)

    def test_refund_submission_failure_keeps_cancellation_committed(self):
        db = FakeDB(self.order, payment=self.payment)

        with kiyara.app.test_request_context(
            "/admin/orders/123/status",
            method="POST",
            data={"status": "cancelled"}
        ):
            kiyara.g.user = {"id": 7, "role": "admin"}

            with (
                patch.object(kiyara, "get_db", return_value=db),
                patch.object(
                    kiyara, "query_one",
                    side_effect=[self.order, None]
                ),
                patch.object(kiyara, "query_all", return_value=[]),
                patch.object(
                    kiyara, "_build_order_invoice_pdf",
                    side_effect=RuntimeError("Mock email blocked")
                ),
                patch.object(
                    kiyara, "_submit_razorpay_refund",
                    return_value=False
                ) as refund_mock,
            ):
                response = kiyara.admin_update_order_status(123)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 1)
        self.assertEqual(db.count_sql("update orders"), 1)
        self.assertGreaterEqual(db.commits, 1)
        refund_mock.assert_called_once_with(9001)

    def test_repeated_cancellation_does_not_update_order_again(self):
        cancelled_order = dict(self.order)
        cancelled_order["status"] = "cancelled"
        db = FakeDB(cancelled_order)

        response, refund_mock = self.run_route(
            db, query_results=[cancelled_order]
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 0)
        self.assertEqual(db.count_sql("update orders"), 0)
        self.assertEqual(db.count_sql("update products"), 0)
        refund_mock.assert_not_called()


    def test_unexpected_refund_exception_does_not_misreport_cancellation(self):
        db = FakeDB(self.order, payment=self.payment)

        with kiyara.app.test_request_context(
            "/admin/orders/123/status",
            method="POST",
            data={"status": "cancelled"}
        ):
            kiyara.g.user = {"id": 7, "role": "admin"}

            with (
                patch.object(kiyara, "get_db", return_value=db),
                patch.object(
                    kiyara, "query_one",
                    side_effect=[self.order, None]
                ),
                patch.object(kiyara, "query_all", return_value=[]),
                patch.object(
                    kiyara, "_build_order_invoice_pdf",
                    side_effect=RuntimeError("Mock email blocked")
                ),
                patch.object(
                    kiyara, "_submit_razorpay_refund",
                    side_effect=RuntimeError("Unexpected mock failure")
                ) as refund_mock,
            ):
                response = kiyara.admin_update_order_status(123)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(db.count_sql("insert into razorpay_refunds"), 1)
        self.assertEqual(db.count_sql("update orders"), 1)
        self.assertGreaterEqual(db.commits, 1)
        refund_mock.assert_called_once_with(9001)


if __name__ == "__main__":
    unittest.main(verbosity=2)
