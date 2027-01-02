
"""
KIYARA DAIRY - single-file Flask application
Database schema: kiyara_dairy_xampp_database.sql

Run locally:
    python app.py

Create admin:
    flask --app app create-admin
"""

import json
import os
import re
import uuid
import hmac
import hashlib
import secrets
import smtplib
import ssl
import razorpay
import click

from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from pathlib import Path
from io import BytesIO
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError
from xml.sax.saxutils import escape
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pymysql
from pymysql.cursors import DictCursor
from dotenv import load_dotenv

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle
)

from flask import (
    Flask, abort, flash, current_app, g, jsonify, redirect,
    render_template, request, session, url_for, send_file
)

from kiyara_ai import (
    generate_reply,
    generate_support_reply,
    build_database_reply,
    match_products,
    detect_intent,
    detect_category,
    detect_language,
)

from werkzeug.security import (
    check_password_hash,
    generate_password_hash
)

from werkzeug.utils import secure_filename
import time
import threading
from itsdangerous import (
    URLSafeTimedSerializer,
    BadSignature,
    SignatureExpired
)
# ============================================================
# CONFIGURATION
# ============================================================

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent

from festival_email import register_festival_email

app = Flask(__name__)
register_festival_email(app, lambda: get_db())

# ============================================================
# SEO: Robots.txt and XML Sitemap
# ============================================================

@app.get("/robots.txt")
def robots_txt():
    sitemap_url = request.url_root.rstrip("/") + "/sitemap.xml"

    content = (
        "User-agent: *\n"
        "Allow: /\n"
        f"Sitemap: {sitemap_url}\n"
    )

    return app.response_class(content, mimetype="text/plain")


@app.get("/sitemap.xml")
def sitemap_xml():
    base_url = request.url_root.rstrip("/")

    public_pages = [
        "/",
        "/products",
        "/offers",
        "/subscriptions",
        "/contact",
    ]

    urls = "".join(
        f"<url><loc>{base_url}{path}</loc></url>"
        for path in public_pages
    )

    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"{urls}"
        "</urlset>"
    )

    return app.response_class(xml, mimetype="application/xml")


app.config.update(
    SECRET_KEY=os.getenv(
        "SECRET_KEY",
        "CHANGE-THIS-SECRET-KEY-BEFORE-DEPLOYMENT"
    ),
    MAX_CONTENT_LENGTH=60 * 1024 * 1024,  # product image + optional video
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv(
        "SESSION_COOKIE_SECURE", "0"
    ) == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)

# Remember Me session duration:
# Normal login = 12 hours; Remember Me = 30 days.
from flask.sessions import SecureCookieSessionInterface

class KiyaraSessionInterface(SecureCookieSessionInterface):
    def get_expiration_time(self, app, session):
        if session.get("_remember_me_30d"):
            return datetime.now(timezone.utc) + timedelta(days=30)

        return super().get_expiration_time(app, session)

app.session_interface = KiyaraSessionInterface()

RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET")

razorpay_client = razorpay.Client(
    auth=(RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET)
)
# ============================================================
# CSRF PROTECTION
# ============================================================

try:
    from flask_wtf.csrf import CSRFProtect

    csrf = CSRFProtect(app)

except ImportError:
    csrf = None


# ============================================================
# FESTIVAL THEME MANAGEMENT
# ============================================================

from festival_theme import festival_theme_bp, get_active_festival_theme
app.register_blueprint(
    festival_theme_bp,
    url_prefix="/admin/festivetheme"
)


# ============================================================
# GOOGLE OAUTH CONFIGURATION
# ============================================================

try:
    from authlib.integrations.flask_client import OAuth

    oauth = OAuth(app)

    GOOGLE_OAUTH_ENABLED = bool(
        os.getenv("GOOGLE_CLIENT_ID")
        and os.getenv("GOOGLE_CLIENT_SECRET")
    )

    if GOOGLE_OAUTH_ENABLED:
        oauth.register(
            name="google",
            client_id=os.getenv("GOOGLE_CLIENT_ID"),
            client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
            server_metadata_url=(
                "https://accounts.google.com/"
                ".well-known/openid-configuration"
            ),
            client_kwargs={
                "scope": "openid email profile"
            },
        )

except ImportError:
    oauth = None
    GOOGLE_OAUTH_ENABLED = False


# ============================================================
# CLOUDINARY CONFIGURATION
# ============================================================

CLOUDINARY_ENABLED = all(
    os.getenv(key)
    for key in (
        "CLOUDINARY_CLOUD_NAME",
        "CLOUDINARY_API_KEY",
        "CLOUDINARY_API_SECRET",
    )
)

if CLOUDINARY_ENABLED:
    import cloudinary
    import cloudinary.uploader

    cloudinary.config(
        cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
        api_key=os.getenv("CLOUDINARY_API_KEY"),
        api_secret=os.getenv("CLOUDINARY_API_SECRET"),
        secure=True,
    )


# ============================================================


# ============================================================
# RAZORPAY REFUND WEBHOOK
# ============================================================


def _submit_razorpay_refund(refund_id):
    """Submit one previously committed full-refund request to Razorpay."""
    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT r.id, r.payment_id, r.requested_amount,
                       r.idempotency_key, r.status,
                       p.provider_payment_id, p.status AS payment_status
                FROM razorpay_refunds r
                JOIN payments p ON p.id = r.payment_id
                WHERE r.id=%s
                """,
                (refund_id,)
            )
            record = cur.fetchone()

            if not record or record["status"] != "requested":
                return False

            if (
                record["payment_status"] != "captured"
                or not record["provider_payment_id"]
            ):
                cur.execute(
                    """
                    UPDATE razorpay_refunds
                    SET status='requires_review',
                        failure_reason=%s
                    WHERE id=%s AND status='requested'
                    """,
                    (
                        "Payment is not captured or gateway payment ID is missing.",
                        refund_id
                    )
                )
                db.commit()
                return False

            amount_paise = int(
                Decimal(str(record["requested_amount"])) * 100
            )

            if amount_paise <= 0:
                cur.execute(
                    """
                    UPDATE razorpay_refunds
                    SET status='requires_review',
                        failure_reason=%s
                    WHERE id=%s
                    """,
                    ("Invalid refund amount.", refund_id)
                )
                db.commit()
                return False

            cur.execute(
                """
                UPDATE razorpay_refunds
                SET status='processing'
                WHERE id=%s AND status='requested'
                """,
                (refund_id,)
            )

            if cur.rowcount != 1:
                db.rollback()
                return False

        db.commit()

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Could not prepare Razorpay refund record %s", refund_id
        )
        return False

    try:
        gateway_response = razorpay_client.payment.refund(
            record["provider_payment_id"],
            {"amount": amount_paise},
            headers={
                "X-Refund-Idempotency": record["idempotency_key"]
            }
        )

        gateway_refund_id = str(
            gateway_response.get("id") or ""
        ).strip()

        gateway_status = str(
            gateway_response.get("status") or ""
        ).strip()

        if not gateway_refund_id:
            raise RuntimeError(
                "Razorpay response did not contain a refund ID."
            )

        response_json = json.dumps(
            gateway_response,
            ensure_ascii=False,
            default=str
        )

        with db.cursor() as cur:
            cur.execute(
                """
                UPDATE razorpay_refunds
                SET gateway_refund_id=%s,
                    gateway_status=%s,
                    response_payload=%s,
                    status=CASE
                        WHEN %s='failed' THEN 'failed'
                        ELSE 'processing'
                    END,
                    failure_reason=CASE
                        WHEN %s='failed'
                        THEN 'Razorpay returned a failed refund response.'
                        ELSE NULL
                    END
                WHERE id=%s
                  AND status='processing'
                """,
                (
                    gateway_refund_id,
                    gateway_status or None,
                    response_json,
                    gateway_status,
                    gateway_status,
                    refund_id
                )
            )

        db.commit()
        return gateway_status != "failed"

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Razorpay refund submission failed or response was uncertain. "
            "Refund record ID: %s",
            refund_id
        )

        try:
            with db.cursor() as cur:
                cur.execute(
                    """
                    UPDATE razorpay_refunds
                    SET status='requires_review',
                        failure_reason=%s
                    WHERE id=%s
                      AND status='processing'
                """,
                    (
                        "Gateway response was uncertain. Reconcile with Razorpay "
                        "before any retry.",
                        refund_id
                    )
                )
            db.commit()
        except Exception:
            db.rollback()
            current_app.logger.exception(
                "Could not save refund reconciliation status for record %s",
                refund_id
            )

        return False


@app.post("/webhooks/razorpay/refunds")
def razorpay_refund_webhook():
    webhook_secret = (RAZORPAY_WEBHOOK_SECRET or "").strip()
    if not webhook_secret:
        current_app.logger.error(
            "Razorpay refund webhook rejected: webhook secret is not configured."
        )
        return "Webhook is not configured.", 503

    raw_body = request.get_data(cache=True)
    received_signature = (
        request.headers.get("X-Razorpay-Signature") or ""
    ).strip()

    expected_signature = hmac.new(
        webhook_secret.encode("utf-8"),
        raw_body,
        hashlib.sha256
    ).hexdigest()

    if not received_signature or not hmac.compare_digest(
        expected_signature, received_signature
    ):
        current_app.logger.warning(
            "Razorpay refund webhook rejected: invalid signature."
        )
        return "Invalid webhook signature.", 400

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return "Invalid JSON payload.", 400

    # Reject valid JSON values that are not JSON objects.
    if not isinstance(payload, dict):
        return "Invalid webhook payload structure.", 400

    event_type = str(payload.get("event") or "").strip()
    supported_events = {
        "refund.created",
        "refund.processed",
        "refund.failed",
        "refund.speed_changed",
    }

    # Validate supported refund event structure before database access.
    if event_type in supported_events:
        event_payload = payload.get("payload")
        if not isinstance(event_payload, dict):
            return "Invalid refund event structure.", 400

        refund_data = event_payload.get("refund")
        if not isinstance(refund_data, dict):
            return "Invalid refund event structure.", 400

        refund_entity = refund_data.get("entity")
        if not isinstance(refund_entity, dict):
            return "Invalid refund event structure.", 400

        if not str(refund_entity.get("id") or "").strip():
            return "Refund event is missing its refund ID.", 400

        if not str(refund_entity.get("payment_id") or "").strip():
            return "Refund event is missing its payment ID.", 400

    event_id = (
        request.headers.get("x-razorpay-event-id") or ""
    ).strip()

    if not event_id:
        event_id = hashlib.sha256(raw_body).hexdigest()

    if len(event_id) > 150:
        return "Invalid event ID.", 400

    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT IGNORE INTO razorpay_webhook_events
                    (event_id, event_type, processing_status, payload)
                VALUES (%s, %s, 'received', %s)
                """,
                (
                    event_id,
                    event_type or "unknown",
                    raw_body.decode("utf-8")
                )
            )

            if cur.rowcount == 0:
                db.commit()
                return "Duplicate event acknowledged.", 200

            if event_type not in supported_events:
                cur.execute(
                    """
                    UPDATE razorpay_webhook_events
                    SET processing_status='processed',
                        processed_at=NOW()
                    WHERE event_id=%s
                    """,
                    (event_id,)
                )
                db.commit()
                return "Event ignored.", 200

            gateway_refund_id = str(
                refund_entity.get("id") or ""
            ).strip()

            gateway_payment_id = str(
                refund_entity.get("payment_id") or ""
            ).strip()

            gateway_status = str(
                refund_entity.get("status") or ""
            ).strip()

            if not gateway_payment_id or not gateway_refund_id:
                raise ValueError("Refund event is missing gateway identifiers.")

            cur.execute(
                """
                SELECT id
                FROM payments
                WHERE provider='razorpay'
                  AND provider_payment_id=%s
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (gateway_payment_id,)
            )
            payment_record = cur.fetchone()

            if not payment_record:
                raise RuntimeError(
                    "No matching Razorpay payment record exists."
                )

            cur.execute(
                """
                SELECT id, order_id, payment_id, requested_amount,
                       currency, status, gateway_refund_id,
                       failure_reason
                FROM razorpay_refunds
                WHERE payment_id=%s
                FOR UPDATE
                """,
                (payment_record["id"],)
            )
            refund_record = cur.fetchone()

            if not refund_record:
                raise RuntimeError(
                    "No matching local refund request exists for this gateway payment."
                )

            existing_gateway_refund_id = (
                refund_record.get("gateway_refund_id") or ""
            )

            if (
                existing_gateway_refund_id
                and existing_gateway_refund_id != gateway_refund_id
            ):
                cur.execute(
                    """
                    UPDATE razorpay_refunds
                    SET status='requires_review',
                        failure_reason=%s,
                        gateway_status=%s,
                        processed_at=NULL
                    WHERE id=%s
                    """,
                    (
                        "Gateway refund ID does not match the stored refund.",
                        gateway_status,
                        refund_record["id"]
                    )
                )
                cur.execute(
                    """
                    UPDATE razorpay_webhook_events
                    SET processing_status='processed',
                        processed_at=NOW()
                    WHERE event_id=%s
                    """,
                    (event_id,)
                )
                db.commit()
                current_app.logger.error(
                    "Refund ID mismatch requires manual review. Event ID: %s",
                    event_id
                )
                return "Refund requires manual review.", 200

            response_payload = json.dumps(
                refund_entity,
                ensure_ascii=False,
                separators=(",", ":")
            )

            current_refund_status = refund_record["status"]

            # Manual review and completed states are protected from delayed events.
            if current_refund_status == "requires_review":
                new_status = "requires_review"
            elif current_refund_status == "processed":
                new_status = "processed"
            elif event_type == "refund.processed":
                new_status = "processed"
            elif event_type == "refund.failed":
                new_status = "failed"
            elif event_type == "refund.created":
                new_status = (
                    "processing"
                    if current_refund_status in {"requested", "processing"}
                    else current_refund_status
                )
            else:
                new_status = current_refund_status

            failure_reason = (
                refund_record.get("failure_reason")
                if current_refund_status == "requires_review"
                else None
            )

            if event_type == "refund.failed" and new_status == "failed":
                failure_reason = (
                    refund_entity.get("error_description")
                    or refund_entity.get("error_reason")
                    or "Razorpay reported that the refund failed."
                )
                failure_reason = str(failure_reason)[:1000]

            cur.execute(
                """
                UPDATE razorpay_refunds
                SET status=%s,
                    gateway_refund_id=%s,
                    gateway_status=%s,
                    response_payload=%s,
                    failure_reason=%s,
                    processed_at=CASE
                        WHEN %s='processed' THEN NOW()
                        ELSE processed_at
                    END
                WHERE id=%s
                """,
                (
                    new_status,
                    gateway_refund_id,
                    gateway_status or None,
                    response_payload,
                    failure_reason,
                    new_status,
                    refund_record["id"]
                )
            )

            customer_refund_notification = None

            if (
                event_type == "refund.failed"
                and new_status == "failed"
                and current_refund_status != "failed"
            ):
                customer_refund_notification = (
                    "Razorpay refund failed",
                    "Your refund could not be processed by the payment gateway. "
                    "Please contact KIYARA support for assistance."
                )

            if event_type == "refund.processed":
                gateway_amount = int(refund_entity.get("amount") or 0)
                requested_paise = int(
                    Decimal(str(refund_record["requested_amount"])) * 100
                )

                gateway_currency = str(
                    refund_entity.get("currency") or ""
                ).strip().upper()

                requested_currency = str(
                    refund_record.get("currency") or ""
                ).strip().upper()

                if (
                    gateway_amount != requested_paise
                    or not gateway_currency
                    or gateway_currency != requested_currency
                ):
                    mismatch_reason = (
                        "Gateway refund amount or currency does not match "
                        "the requested full refund."
                    )
                    cur.execute(
                        """
                        UPDATE razorpay_refunds
                        SET status='requires_review',
                            failure_reason=%s,
                            processed_at=NULL
                        WHERE id=%s
                        """,
                        (mismatch_reason, refund_record["id"])
                    )
                elif current_refund_status != "requires_review":
                    cur.execute(
                        """
                        UPDATE payments
                        SET status='refunded'
                        WHERE id=%s
                          AND provider='razorpay'
                        """,
                        (refund_record["payment_id"],)
                    )

                    cur.execute(
                        """
                        UPDATE orders
                        SET payment_status='refunded'
                        WHERE id=%s
                        """,
                        (refund_record["order_id"],)
                    )

                    if current_refund_status != "processed":
                        customer_refund_notification = (
                            "Razorpay refund processed",
                            "Your full Razorpay refund has been successfully "
                            "processed by Razorpay. Your bank may take "
                            "additional time to reflect the credit."
                        )

            if customer_refund_notification:
                cur.execute(
                    """
                    SELECT user_id
                    FROM orders
                    WHERE id=%s
                    FOR UPDATE
                    """,
                    (refund_record["order_id"],)
                )
                order_owner = cur.fetchone()

                if not order_owner or not order_owner.get("user_id"):
                    raise RuntimeError(
                        "Refund notification recipient could not be verified."
                    )

                cur.execute(
                    """
                    INSERT INTO notifications
                        (user_id, title, message, link_url)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        order_owner["user_id"],
                        customer_refund_notification[0],
                        customer_refund_notification[1],
                        url_for(
                            "my_order_detail",
                            order_id=refund_record["order_id"]
                        )
                    )
                )

            cur.execute(
                """
                UPDATE razorpay_webhook_events
                SET processing_status='processed',
                    processed_at=NOW()
                WHERE event_id=%s
                """,
                (event_id,)
            )

        db.commit()
        return "Webhook processed.", 200

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Razorpay refund webhook processing failed. Event ID: %s",
            event_id
        )
        return "Webhook processing failed; retry may be attempted.", 500


if csrf is not None:
    csrf.exempt(razorpay_refund_webhook)


# DATABASE CONNECTION
# ============================================================

def get_db():
    if "db" not in g:
        db_ssl_ca = os.getenv("DB_SSL_CA", "").strip()
        db_ssl_options = {}

        # Enable certificate-verified TLS only when explicitly configured.
        # Local MariaDB behavior remains unchanged when DB_SSL_CA is empty.
        if db_ssl_ca:
            db_ssl_options = {
                "ssl": {"ca": db_ssl_ca},
                "ssl_verify_cert": True,
                "ssl_verify_identity": True,
            }

        g.db = pymysql.connect(
            host=os.getenv("DB_HOST", "127.0.0.1"),
            port=int(os.getenv("DB_PORT", "3306")),
            user=os.getenv("DB_USER", "root"),
            password=os.getenv("DB_PASSWORD", ""),
            database=os.getenv("DB_NAME", "kiyara_dairy"),
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=False,
            connect_timeout=10,
            **db_ssl_options,
        )

    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)

    if db is not None:
        db.close()


def query_one(sql, params=()):
    with get_db().cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def query_all(sql, params=()):
    with get_db().cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def execute(sql, params=(), commit=True):
    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(sql, params)
            result = cur.lastrowid

        if commit:
            db.commit()

        return result

    except Exception:
        db.rollback()
        raise


# ============================================================
# LOAD LOGGED-IN USER
# ============================================================

@app.before_request
def load_logged_in_user():
    user_id = session.get("user_id")

    if user_id:
        g.user = query_one(
            """
            SELECT
                id,
                full_name,
                email,
                phone,
                role,
                profile_image_url,
                date_of_birth
            FROM users
            WHERE id=%s AND is_active=1
            """,
            (user_id,)
        )

        # Clear invalid or deactivated user sessions.
        if not g.user:
            session.clear()

    else:
        g.user = None


# ============================================================
# DELIVERY PARTNER ROUTE RESTRICTION
# ============================================================

@app.before_request
def restrict_delivery_partner_routes():
    user = getattr(g, "user", None)

    if not user or user.get("role") != "delivery_partner":
        return None

    endpoint = request.endpoint or ""

    allowed_endpoints = {
        "static",
        "login",
        "logout",
        "delivery_partner_dashboard",
    }

    if endpoint in allowed_endpoints:
        return None

    # Future partner-only actions must use this endpoint prefix.
    if endpoint.startswith("delivery_partner_"):
        return None

    abort(403)


# ============================================================
# COMMON TEMPLATE DATA
# ============================================================

@app.context_processor
def inject_common_data():
    count = 0

    if getattr(g, "user", None):
        row = query_one(
            """
            SELECT COALESCE(SUM(ci.quantity), 0) AS item_count
            FROM carts c
            LEFT JOIN cart_items ci ON ci.cart_id = c.id
            WHERE c.user_id=%s
            """,
            (g.user["id"],)
        )

        count = int(row["item_count"]) if row else 0
    # Birthday theme date uses India Standard Time.
    birthday_today_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    birthday_mode = False
    birthday_customer_name = ""

    logged_in_user = getattr(g, "user", None)

    if logged_in_user and logged_in_user.get("role") == "customer":
        dob = logged_in_user.get("date_of_birth")

        if dob:
            birthday_mode = (
                dob.month == birthday_today_date.month
                and dob.day == birthday_today_date.day
            )

        birthday_customer_name = (
            logged_in_user.get("full_name") or "KIYARA Member"
        )

    # Birthday experience takes priority over festival styling.
    festival_theme = None
    if (
        not birthday_mode
        and (
            logged_in_user is None
            or logged_in_user.get("role") == "customer"
        )
    ):
        festival_theme = get_active_festival_theme()

    return {
        "birthday_mode": birthday_mode,
        "birthday_customer_name": birthday_customer_name,
        "birthday_today_date": birthday_today_date,
        "festival_theme": festival_theme,
        "festival_mode": bool(festival_theme),
        "cart_count": count,
        "current_year": datetime.now().year,
        "current_user": getattr(g, "user", None),
        "current_app": current_app,
        "google_login_url": (
            url_for("google_login")
            if GOOGLE_OAUTH_ENABLED
            else "#"
        ),
        "notifications_url": (url_for("notifications") if getattr(g, "user", None) else url_for("login")),
    }


# ============================================================
# AUTHENTICATION DECORATORS
# ============================================================

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):

        if not g.user:
            flash(
                "Please log in to continue.",
                "warning"
            )

            return redirect(
                url_for("login", next=request.path)
            )

        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):

        if not g.user:
            flash(
                "Admin login required.",
                "warning"
            )

            return redirect(url_for("login"))

        if g.user["role"] != "admin":
            abort(403)

        return view(*args, **kwargs)

    return wrapped


def delivery_partner_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))

        if g.user.get("role") != "delivery_partner":
            abort(403)

        return view(*args, **kwargs)

    return wrapped


# ============================================================
# CART AND WISHLIST HELPERS
# ============================================================

def get_or_create_cart(user_id):
    cart = query_one(
        "SELECT id FROM carts WHERE user_id=%s",
        (user_id,)
    )

    if cart:
        return cart["id"]

    return execute(
        "INSERT INTO carts (user_id) VALUES (%s)",
        (user_id,)
    )


def get_or_create_wishlist(user_id):
    wishlist = query_one(
        "SELECT id FROM wishlists WHERE user_id=%s",
        (user_id,)
    )

    if wishlist:
        return wishlist["id"]

    return execute(
        "INSERT INTO wishlists (user_id) VALUES (%s)",
        (user_id,)
    )


# ============================================================
# GENERAL HELPERS
# ============================================================

def make_slug(value):
    slug = re.sub(
        r"[^a-z0-9]+",
        "-",
        value.lower()
    ).strip("-")

    return slug or f"product-{uuid.uuid4().hex[:8]}"


def save_image(file_storage, folder):
    if not file_storage or not file_storage.filename:
        return None

    allowed = {"jpg", "jpeg", "png", "webp"}

    ext = (
        file_storage.filename.rsplit(".", 1)[-1].lower()
        if "." in file_storage.filename
        else ""
    )

    if ext not in allowed:
        raise ValueError(
            "Use JPG, JPEG, PNG or WEBP images only."
        )

    stream = file_storage.stream
    current_position = stream.tell()
    stream.seek(0, os.SEEK_END)
    image_size = stream.tell()
    stream.seek(current_position)
    if image_size > 5 * 1024 * 1024:
        raise ValueError("Product image must be 5 MB or smaller.")

    if CLOUDINARY_ENABLED:
        result = cloudinary.uploader.upload(
            file_storage,
            folder=f"kiyara/{folder}",
            resource_type="image",
            transformation=[
                {
                    "quality": "auto",
                    "fetch_format": "auto"
                }
            ]
        )

        return result["secure_url"]

    # Local development fallback.
    upload_dir = (
        BASE_DIR / "static" / "uploads" / folder
    )

    upload_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    filename = (
        f"{uuid.uuid4().hex}_"
        f"{secure_filename(file_storage.filename)}"
    )

    file_storage.save(upload_dir / filename)

    return url_for(
        "static",
        filename=f"uploads/{folder}/{filename}"
    )


def save_product_video(file_storage):
    """Validate and save an optional product video."""
    if not file_storage or not file_storage.filename:
        return None

    allowed = {"mp4", "webm", "mov"}
    ext = (
        file_storage.filename.rsplit(".", 1)[-1].lower()
        if "." in file_storage.filename else ""
    )
    if ext not in allowed:
        raise ValueError("Use MP4, WEBM or MOV video files only.")

    # Enforce a 50 MB video limit independently of the overall request limit.
    stream = file_storage.stream
    current_position = stream.tell()
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(current_position)
    if size > 50 * 1024 * 1024:
        raise ValueError("Product video must be 50 MB or smaller.")

    if CLOUDINARY_ENABLED:
        result = cloudinary.uploader.upload(
            file_storage,
            folder="kiyara/products/videos",
            resource_type="video",
            eager_async=False
        )
        return result["secure_url"]

    upload_dir = BASE_DIR / "static" / "uploads" / "product_videos"
    upload_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}_{secure_filename(file_storage.filename)}"
    file_storage.save(upload_dir / filename)
    return url_for("static", filename=f"uploads/product_videos/{filename}")


def validate_product_form():
    """Read and validate product fields and ingredient rows."""
    name = request.form.get("name", "").strip()
    category_id = request.form.get("category_id", type=int)
    description = request.form.get("description", "").strip()
    benefits = request.form.get("benefits", "").strip()
    package_type = request.form.get("package_type", "").strip().lower()
    package_quantity = request.form.get("package_quantity", type=int)
    package_measure = request.form.get("package_measure", "").strip().lower()
    price = Decimal(request.form.get("price", "0"))
    stock = int(request.form.get("stock_quantity", "0"))

    if not name or len(name) > 180:
        raise ValueError("Enter a valid product name.")
    if not category_id or not query_one(
        "SELECT id FROM categories WHERE id=%s AND is_active=1",
        (category_id,)
    ):
        raise ValueError("Select an active product category.")
    if price <= 0 or price > Decimal("99999999.99"):
        raise ValueError("Enter a valid product price.")
    if stock < 0:
        raise ValueError("Stock quantity cannot be negative.")
    if package_type not in {"packet", "bottle", "box"}:
        raise ValueError("Select Packet, Bottle or Box.")
    if not package_quantity or package_quantity <= 0:
        raise ValueError("Enter a valid package quantity.")
    if package_measure not in {"ml", "g"}:
        raise ValueError("Select ml or grams.")

    # Keep the legacy field populated for existing templates/cart code.
    unit_label = package_type

    names = request.form.getlist("ingredient_name[]")
    quantities = request.form.getlist("ingredient_quantity[]")
    units = request.form.getlist("ingredient_unit[]")
    ingredients = []
    for index in range(max(len(names), len(quantities), len(units))):
        ingredient_name = names[index].strip() if index < len(names) else ""
        quantity_text = quantities[index].strip() if index < len(quantities) else ""
        unit = units[index].strip().lower() if index < len(units) else ""
        if not ingredient_name and not quantity_text and not unit:
            continue
        if not ingredient_name or not quantity_text or unit not in {
            "mg", "g", "kg", "ml", "l", "piece", "tbsp", "tsp"
        }:
            raise ValueError("Complete every ingredient name, quantity and unit.")
        quantity = Decimal(quantity_text)
        if quantity <= 0:
            raise ValueError("Ingredient quantities must be greater than zero.")
        ingredients.append((ingredient_name[:180], quantity, unit))

    return {
        "name": name,
        "category_id": category_id,
        "description": description or None,
        "benefits": benefits or None,
        "package_type": package_type,
        "package_quantity": package_quantity,
        "package_measure": package_measure,
        "price": price,
        "stock": stock,
        "unit_label": unit_label,
        "ingredients": ingredients,
    }


def replace_product_ingredients(product_id, ingredients):
    """Replace the ingredient rows inside the caller's DB transaction."""
    db = get_db()
    with db.cursor() as cur:
        cur.execute(
            "DELETE FROM product_ingredients WHERE product_id=%s",
            (product_id,)
        )
        for order, (ingredient_name, quantity, unit) in enumerate(ingredients):
            cur.execute(
                """
                INSERT INTO product_ingredients
                    (product_id, ingredient_name, quantity, unit, display_order)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (product_id, ingredient_name, quantity, unit, order)
            )


# ============================================================
# HOME PAGE
# ============================================================

@app.get("/")
def index():
    featured = query_all(
        """
        SELECT p.*, c.name AS category_name
        FROM products p
        JOIN categories c ON c.id=p.category_id
        WHERE p.is_active=1
        ORDER BY p.is_featured DESC, p.created_at DESC
        LIMIT 8
        """
    )

    categories = query_all(
        """
        SELECT id, name, slug, image_url
        FROM categories
        WHERE is_active=1
        ORDER BY display_order, name
        LIMIT 8
        """
    )

    # Active admin-published offers for homepage banner carousel
    offers = query_all(
        """
        SELECT *
        FROM offers
        WHERE is_active=1
          AND archived_at IS NULL
          AND (starts_at IS NULL OR starts_at<=NOW())
          AND (ends_at IS NULL OR ends_at>=NOW())
        ORDER BY created_at DESC
        LIMIT 10
        """
    )

    _attach_special_offer_badges(featured)

    _attach_special_offer_badges(featured)

    # Public customer website experiences (active reviews only).
    website_reviews = query_all(
        """
        SELECT
            wer.id,
            wer.rating,
            wer.review_text,
            wer.created_at,
            u.full_name,
            u.profile_image_url
        FROM website_experience_reviews wer
        JOIN users u ON u.id = wer.user_id
        WHERE wer.is_deleted = 0
          AND u.role = 'customer'
          AND u.is_active = 1
        ORDER BY wer.created_at DESC
        LIMIT 8
        """
    )

    website_review_stats = query_one(
        """
        SELECT
            COUNT(*) AS review_count,
            COALESCE(AVG(rating), 0) AS average_rating
        FROM website_experience_reviews
        WHERE is_deleted = 0
        """
    ) or {"review_count": 0, "average_rating": 0}

    return render_template(
        "index.html",
        featured_products=featured,
        categories=categories,
        offers=offers,
        website_reviews=website_reviews,
        website_review_stats=website_review_stats
    )


# ============================================================
# PRODUCTS PAGE
# ============================================================

@app.get("/products")
def products():
    category_slug = request.args.get(
        "category", ""
    ).strip()

    search = request.args.get(
        "q", ""
    ).strip()

    sql = """
        SELECT
            p.*,
            c.name AS category_name,
            COALESCE(review_stats.average_rating, 0) AS avg_rating,
            COALESCE(review_stats.review_count, 0) AS review_count
        FROM products p
        JOIN categories c ON c.id=p.category_id
        LEFT JOIN (
            SELECT
                product_id,
                ROUND(AVG(rating), 1) AS average_rating,
                COUNT(*) AS review_count
            FROM reviews
            GROUP BY product_id
        ) AS review_stats ON review_stats.product_id = p.id
        WHERE p.is_active=1
    """

    params = []

    if category_slug:
        sql += " AND c.slug=%s"
        params.append(category_slug)

    if search:
        sql += """
            AND (
                p.name LIKE %s
                OR p.description LIKE %s
            )
        """

        params.extend([
            f"%{search}%",
            f"%{search}%"
        ])

    sql += """
        ORDER BY p.is_featured DESC, p.created_at DESC
    """

    product_rows = query_all(
        sql,
        tuple(params)
    )

    wishlist_product_ids = set()
    if g.user and g.user.get("role") == "customer":
        saved_wishlist = query_one(
            "SELECT id FROM wishlists WHERE user_id=%s",
            (g.user["id"],)
        )
        if saved_wishlist:
            saved_rows = query_all(
                "SELECT product_id FROM wishlist_items WHERE wishlist_id=%s",
                (saved_wishlist["id"],)
            )
            wishlist_product_ids = {
                int(row["product_id"]) for row in saved_rows
            }

    category_rows = query_all(
        """
        SELECT id, name, slug, image_url
        FROM categories
        WHERE is_active=1
        ORDER BY display_order, name
        """
    )

    _attach_special_offer_badges(product_rows)

    _attach_special_offer_badges(product_rows)

    return render_template(
        "user/products.html",
        products=product_rows,
        categories=category_rows,
        selected_category=category_slug,
        search=search,
        wishlist_product_ids=wishlist_product_ids
    )



# ============================================================
# PRODUCT DETAILS, REVIEWS AND REVIEW LIKES
# ============================================================



# ============================================================
# PRODUCT DETAILS, REVIEWS AND RELATED PRODUCTS
# ============================================================

@app.get("/product/<slug>")
def product_detail(slug):

    # --------------------------------------------------------
    # 1. GET PRODUCT DETAILS
    # --------------------------------------------------------
    product = query_one(
        """
        SELECT p.*, c.name AS category_name
        FROM products p
        JOIN categories c ON c.id = p.category_id
        WHERE p.slug = %s
          AND p.is_active = 1
        """,
        (slug,)
    )

    if not product:
        abort(404)

    current_user_id = g.user["id"] if g.user else 0

    wishlist_product_ids = set()
    if g.user and g.user.get("role") == "customer":
        saved_wishlist = query_one(
            "SELECT id FROM wishlists WHERE user_id=%s",
            (g.user["id"],)
        )
        if saved_wishlist:
            saved_rows = query_all(
                "SELECT product_id FROM wishlist_items WHERE wishlist_id=%s",
                (saved_wishlist["id"],)
            )
            wishlist_product_ids = {
                int(row["product_id"]) for row in saved_rows
            }

    is_in_wishlist = int(product["id"]) in wishlist_product_ids

    # --------------------------------------------------------
    # 2. CALCULATE ACTUAL CUSTOMER REVIEW RATING
    # --------------------------------------------------------
    review_summary = query_one(
        """
        SELECT
            COALESCE(ROUND(AVG(rating), 1), 0) AS average_rating,
            COUNT(*) AS review_count
        FROM reviews
        WHERE product_id = %s
        """,
        (product["id"],)
    )

    # --------------------------------------------------------
    # 3. GET PRODUCT REVIEWS AND LIKE INFORMATION
    # --------------------------------------------------------
    reviews = query_all(
        """
        SELECT
            r.id,
            r.user_id,
            r.rating,
            r.title,
            r.comment,
            r.created_at,
            r.is_verified_purchase,
            u.full_name,
            u.profile_image_url,

            (
                SELECT COUNT(*)
                FROM review_likes rl
                WHERE rl.review_id = r.id
            ) AS like_count,

            (
                SELECT COUNT(*)
                FROM review_likes rl
                WHERE rl.review_id = r.id
                  AND rl.user_id = %s
            ) AS liked_by_current_user

        FROM reviews r
        JOIN users u ON u.id = r.user_id
        WHERE r.product_id = %s
        ORDER BY r.created_at DESC
        LIMIT 50
        """,
        (current_user_id, product["id"])
    )

    # --------------------------------------------------------
    # 4. MORE LIKE THIS - FIRST PREFERENCE: SAME CATEGORY
    # --------------------------------------------------------
    related_products = query_all(
        """
        SELECT
            id,
            name,
            slug,
            price,
            compare_at_price,
            unit_label,
            image_url,
            average_rating,
            review_count
        FROM products
        WHERE category_id = %s
          AND id != %s
          AND is_active = 1
        ORDER BY is_featured DESC, created_at DESC
        LIMIT 4
        """,
        (product["category_id"], product["id"])
    )

    # --------------------------------------------------------
    # 5. FALLBACK: OTHER CATEGORIES
    # Only when same-category products are unavailable.
    # --------------------------------------------------------
    if not related_products:

        related_products = query_all(
            """
            SELECT
                id,
                name,
                slug,
                price,
                compare_at_price,
                unit_label,
                image_url,
                average_rating,
                review_count
            FROM products
            WHERE category_id != %s
              AND id != %s
              AND is_active = 1
            ORDER BY is_featured DESC, created_at DESC
            LIMIT 4
            """,
            (product["category_id"], product["id"])
        )

    # --------------------------------------------------------
    # 6. RENDER PRODUCT DETAILS PAGE
    # --------------------------------------------------------
    _attach_special_offer_badges([product] + related_products)

    _attach_special_offer_badges([product] + related_products)

    return render_template(
        "user/product_details.html",
        product=product,
        reviews=reviews,
        review_summary=review_summary,
        related_products=related_products,
        current_user_id=current_user_id,
        wishlist_product_ids=wishlist_product_ids,
        is_in_wishlist=is_in_wishlist
    )

# ============================================================
# SUBMIT PRODUCT REVIEW
# ============================================================

@app.post("/product/<slug>/review")
@login_required
def submit_product_review(slug):

    if g.user["role"] != "customer":
        flash("Only customers can submit product reviews.", "warning")
        return redirect(url_for("product_detail", slug=slug))

    product = query_one(
        """
        SELECT id, slug
        FROM products
        WHERE slug = %s AND is_active = 1
        """,
        (slug,)
    )

    if not product:
        abort(404)

    rating_value = request.form.get("rating", "").strip()
    title = request.form.get("title", "").strip()
    comment = request.form.get("comment", "").strip()

    try:
        rating = int(rating_value)
    except (TypeError, ValueError):
        rating = 0

    if rating < 1 or rating > 5:
        flash("Please select a rating between 1 and 5 stars.", "warning")
        return redirect(url_for("product_detail", slug=slug))

    if not comment:
        flash("Please write your review.", "warning")
        return redirect(url_for("product_detail", slug=slug))

    if len(title) > 180:
        flash("Review title must be 180 characters or fewer.", "warning")
        return redirect(url_for("product_detail", slug=slug))

    if len(comment) > 5000:
        flash("Review must be 5000 characters or fewer.", "warning")
        return redirect(url_for("product_detail", slug=slug))

    existing_review = query_one(
        """
        SELECT id
        FROM reviews
        WHERE user_id = %s
          AND product_id = %s
        LIMIT 1
        """,
        (g.user["id"], product["id"])
    )

    if existing_review:
        flash(
            "You have already submitted a review for this product.",
            "info"
        )
        return redirect(url_for("product_detail", slug=slug))

    execute(
        """
        INSERT INTO reviews (
            user_id,
            product_id,
            rating,
            title,
            comment,
            is_verified_purchase,
            is_approved
        )
        VALUES (%s, %s, %s, %s, %s, 0, 1)
        """,
        (
            g.user["id"],
            product["id"],
            rating,
            title or None,
            comment
        )
    )

    flash(
        "Thank you! Your review has been published successfully.",
        "success"
    )

    return redirect(url_for("product_detail", slug=slug))


# ============================================================
# AJAX LIKE / UNLIKE PRODUCT REVIEWS
# ============================================================

@app.post("/review/<int:review_id>/like")
@login_required
def toggle_review_like(review_id):

    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("Accept", "").startswith("application/json")
    )

    if g.user["role"] != "customer":
        if is_ajax:
            return jsonify({
                "success": False,
                "message": "Only customers can like reviews."
            }), 403

        flash("Only customers can like reviews.", "warning")
        return redirect(url_for("products"))

    review = query_one(
        """
        SELECT
            r.id,
            p.slug
        FROM reviews r
        JOIN products p ON p.id = r.product_id
        WHERE r.id = %s
          AND p.is_active = 1
        """,
        (review_id,)
    )

    if not review:
        if is_ajax:
            return jsonify({
                "success": False,
                "message": "Review not found."
            }), 404
        abort(404)

    existing_like = query_one(
        """
        SELECT id
        FROM review_likes
        WHERE review_id = %s
          AND user_id = %s
        """,
        (review_id, g.user["id"])
    )

    if existing_like:
        execute(
            """
            DELETE FROM review_likes
            WHERE review_id = %s
              AND user_id = %s
            """,
            (review_id, g.user["id"])
        )
        liked = False
    else:
        execute(
            """
            INSERT IGNORE INTO review_likes (review_id, user_id)
            VALUES (%s, %s)
            """,
            (review_id, g.user["id"])
        )

        # Read the final state in case the unique index prevented a duplicate.
        like_check = query_one(
            """
            SELECT id
            FROM review_likes
            WHERE review_id = %s
              AND user_id = %s
            """,
            (review_id, g.user["id"])
        )
        liked = bool(like_check)

    like_count = query_one(
        """
        SELECT COUNT(*) AS total
        FROM review_likes
        WHERE review_id = %s
        """,
        (review_id,)
    )

    if is_ajax:
        return jsonify({
            "success": True,
            "liked": liked,
            "like_count": like_count["total"]
        })

    return redirect(url_for("product_detail", slug=review["slug"]))


# ============================================================
# DELETE OWN PRODUCT REVIEW
# ============================================================

@app.post("/review/<int:review_id>/delete")
@login_required
def delete_product_review(review_id):

    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or request.headers.get("Accept", "").startswith("application/json")
    )

    if g.user["role"] != "customer":
        if is_ajax:
            return jsonify({
                "success": False,
                "message": "Only customers can delete reviews."
            }), 403

        flash("Only customers can delete reviews.", "warning")
        return redirect(url_for("products"))

    review = query_one(
        """
        SELECT
            r.id,
            r.product_id,
            p.slug
        FROM reviews r
        JOIN products p ON p.id = r.product_id
        WHERE r.id = %s
          AND r.user_id = %s
        """,
        (review_id, g.user["id"])
    )

    if not review:
        if is_ajax:
            return jsonify({
                "success": False,
                "message": "Review not found or you cannot delete this review."
            }), 404

        flash("You can delete only your own reviews.", "warning")
        return redirect(url_for("products"))

    # Remove likes belonging to this review first.
    execute(
        "DELETE FROM review_likes WHERE review_id = %s",
        (review_id,)
    )

    # Ownership is checked again in the DELETE query.
    execute(
        """
        DELETE FROM reviews
        WHERE id = %s AND user_id = %s
        """,
        (review_id, g.user["id"])
    )

    updated_summary = query_one(
        """
        SELECT
            COALESCE(ROUND(AVG(rating), 1), 0) AS average_rating,
            COUNT(*) AS review_count
        FROM reviews
        WHERE product_id = %s
        """,
        (review["product_id"],)
    )

    if is_ajax:
        return jsonify({
            "success": True,
            "review_id": review_id,
            "average_rating": float(updated_summary["average_rating"]),
            "review_count": int(updated_summary["review_count"])
        })

    flash("Your review has been deleted successfully.", "success")
    return redirect(url_for("product_detail", slug=review["slug"]))


# ============================================================
# EMAIL OTP HELPERS
# ============================================================

def _otp_digest(email, otp):
    payload = f"{email.lower()}:{otp}".encode("utf-8")

    return hmac.new(
        app.config["SECRET_KEY"].encode("utf-8"),
        payload,
        hashlib.sha256
    ).hexdigest()


def _send_otp_email(email, name, otp):
    host = os.getenv(
        "MAIL_SERVER",
        "smtp.gmail.com"
    )

    port = int(
        os.getenv("MAIL_PORT", "587")
    )

    username = os.getenv(
        "MAIL_USERNAME",
        ""
    )

    password = os.getenv(
        "MAIL_PASSWORD",
        ""
    )

    sender = os.getenv(
        "MAIL_DEFAULT_SENDER",
        username
    )

    use_ssl = (
        os.getenv("MAIL_USE_SSL", "0") == "1"
    )

    if not all([username, password, sender]):
        raise RuntimeError(
            "Email service is not configured. "
            "Add MAIL_USERNAME, MAIL_PASSWORD and "
            "MAIL_DEFAULT_SENDER to .env."
        )

    message = EmailMessage()

    message["Subject"] = (
        "Your KIYARA Dairy verification code"
    )

    message["From"] = sender
    message["To"] = email

    message.set_content(
        f"Hello {name},\n\n"
        f"Your KIYARA Dairy verification code is {otp}.\n"
        "It expires in 10 minutes. "
        "Do not share this code with anyone.\n\n"
        "KIYARA Dairy"
    )

    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(
            host,
            port,
            context=context,
            timeout=20
        ) as server:

            server.login(
                username,
                password
            )

            server.send_message(message)

    else:
        with smtplib.SMTP(
            host,
            port,
            timeout=20
        ) as server:

            server.ehlo()

            server.starttls(
                context=context
            )

            server.ehlo()

            server.login(
                username,
                password
            )

            server.send_message(message)


# ============================================================
# ORDER PDF INVOICE AND EMAIL HELPERS
# ============================================================

from xml.sax.saxutils import escape



def _draw_kiyara_invoice_stamp(pdf_canvas, document):
    """Draw the official blue KIYARA brand stamp on invoice PDFs."""
    pdf_canvas.saveState()

    page_width, page_height = document.pagesize
    center_x = page_width - document.rightMargin - (12 * mm)
    center_y = 20 * mm
    radius = 11 * mm
    blue = colors.HexColor("#123FAD")

    pdf_canvas.setStrokeColor(blue)
    pdf_canvas.setFillColor(blue)
    pdf_canvas.setLineWidth(1.8)
    pdf_canvas.circle(center_x, center_y, radius, stroke=1, fill=0)

    pdf_canvas.setLineWidth(0.7)
    pdf_canvas.circle(center_x, center_y, radius - 1.2 * mm, stroke=1, fill=0)

    pdf_canvas.setFont("Helvetica-Bold", 6.5)
    pdf_canvas.drawCentredString(center_x, center_y + 5.5 * mm, "KIYARA DAIRY")

    pdf_canvas.setFont("Helvetica-Bold", 10)
    pdf_canvas.drawCentredString(center_x, center_y - 1.5 * mm, "KIYARA")

    pdf_canvas.setFont("Helvetica-Bold", 5.2)
    pdf_canvas.drawCentredString(center_x, center_y - 6 * mm, "QUALITY YOU CAN TRUST")

    pdf_canvas.restoreState()


def _get_order_discount_breakdown(order_id):
    """Read immutable combo and special-offer discount snapshots for an order."""
    combo_row = query_one(
        """SELECT COALESCE(SUM(discount_amount), 0) AS total
           FROM order_combo_discounts WHERE order_id=%s""",
        (order_id,)
    ) or {}
    combo_savings = Decimal(str(combo_row.get("total") or 0))

    special_discounts = query_all(
        """SELECT id, offer_title, discount_type, discount_value,
                  eligible_subtotal, discount_amount
           FROM order_special_discounts
           WHERE order_id=%s ORDER BY id""",
        (order_id,)
    ) or []

    special_savings = Decimal("0.00")
    for special in special_discounts:
        special["items"] = query_all(
            """SELECT product_name, quantity, unit_price,
                      discount_per_unit, discount_amount
               FROM order_special_discount_items
               WHERE order_special_discount_id=%s ORDER BY id""",
            (special["id"],)
        ) or []
        special_savings += Decimal(str(special.get("discount_amount") or 0))

    return combo_savings, special_discounts, special_savings


def _build_order_invoice_pdf(order_id, cancellation=None):
    """Generate a PDF invoice in memory for an order."""

    buffer = BytesIO()

    order = query_one(
        """
        SELECT
            o.*,
            u.full_name AS customer_name,
            u.email AS customer_email
        FROM orders o
        JOIN users u ON u.id = o.user_id
        WHERE o.id = %s
        """,
        (order_id,)
    )

    if not order:
        raise ValueError("Order not found for invoice.")

    items = query_all(
        """
        SELECT
            product_name,
            quantity,
            unit_label,
            unit_price,
            line_total
        FROM order_items
        WHERE order_id = %s
        ORDER BY id
        """,
        (order_id,)
    )

    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=34 * mm
    )

    styles = getSampleStyleSheet()

    story = []

    story.append(
        Paragraph(
            "KIYARA DAIRY",
            ParagraphStyle(
                "InvoiceTitle",
                parent=styles["Title"],
                textColor=colors.HexColor("#166534"),
                alignment=TA_CENTER,
                fontSize=22
            )
        )
    )

    story.append(
        Paragraph(
            ("ORDER CANCELLATION CONFIRMATION" if cancellation else "ORDER TAX INVOICE"),
            ParagraphStyle(
                "InvoiceSubtitle",
                parent=styles["Normal"],
                alignment=TA_CENTER,
                fontSize=11
            )
        )
    )

    story.append(Spacer(1, 12))

    address = ", ".join(
        str(order.get(key)).strip()
        for key in [
            "shipping_address_line1",
            "shipping_address_line2",
            "shipping_landmark",
            "shipping_city",
            "shipping_state",
            "shipping_postal_code",
            "shipping_country"
        ]
        if order.get(key)
        and str(order.get(key)).strip().lower() not in ("none", "null")
    )

    story.append(Paragraph(
        f"<b>Order Number:</b> {escape(str(order['order_number']))}",
        styles["Normal"]
    ))

    story.append(Paragraph(
        f"<b>Order Date:</b> {escape(str(order.get('placed_at') or ''))}",
        styles["Normal"]
    ))

    if cancellation:
        story.append(Spacer(1, 12))
        story.append(Paragraph(
            "<b>ORDER CANCELLED</b>",
            ParagraphStyle(
                "CancellationStatus",
                parent=styles["Heading2"],
                textColor=colors.HexColor("#b91c1c"),
                alignment=TA_CENTER
            )
        ))
        story.append(Paragraph(
            "<b>Cancellation date:</b> "
            + escape(str(cancellation.get("reviewed_at") or "")),
            styles["Normal"]
        ))
        story.append(Paragraph(
            "<b>Cancellation reason:</b> "
            + escape(str(cancellation.get("reason") or "")),
            styles["Normal"]
        ))

        if cancellation.get("admin_response"):
            story.append(Paragraph(
                "<b>Admin response:</b> "
                + escape(str(cancellation["admin_response"])),
                styles["Normal"]
            ))

        story.append(Paragraph(
            "This document confirms order cancellation only. "
            "It is not confirmation of a payment refund.",
            styles["Normal"]
        ))

    story.append(Spacer(1, 10))

    story.append(Paragraph(
        "<b>Customer Details</b>",
        styles["Heading2"]
    ))

    story.append(Paragraph(
        f"Name: {escape(str(order.get('recipient_name') or order.get('customer_name') or ''))}",
        styles["Normal"]
    ))

    story.append(Paragraph(
        f"Email: {escape(str(order.get('customer_email') or ''))}",
        styles["Normal"]
    ))

    story.append(Paragraph(
        f"Phone: {escape(str(order.get('recipient_phone') or ''))}",
        styles["Normal"]
    ))

    story.append(Paragraph(
        f"Address: {escape(address)}",
        styles["Normal"]
    ))

    story.append(Spacer(1, 14))

    table_data = [[
        "Product",
        "Qty",
        "Unit Price",
        "Total"
    ]]

    for item in items:
        table_data.append([
            Paragraph(
                escape(str(item["product_name"])),
                styles["Normal"]
            ),
            str(item["quantity"]),
            f"Rs. {Decimal(str(item['unit_price'])):.2f}",
            f"Rs. {Decimal(str(item['line_total'])):.2f}"
        ])

    invoice_table = Table(
        table_data,
        colWidths=[75 * mm, 18 * mm, 35 * mm, 35 * mm],
        repeatRows=1
    )

    invoice_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#166534")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#dddddd")),
        ("PADDING", (0, 0), (-1, -1), 7),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT")
    ]))

    story.append(invoice_table)
    story.append(Spacer(1, 14))

    combo_savings, special_discounts, special_savings = (
        _get_order_discount_breakdown(order_id)
    )
    total_discount = Decimal(str(order.get("discount_amount") or 0))
    other_discount = max(
        Decimal("0.00"), total_discount - combo_savings - special_savings
    )

    totals = [
        ["Subtotal", f"Rs. {Decimal(str(order['subtotal'])):.2f}"],
        ["Delivery", f"Rs. {Decimal(str(order['delivery_charge'])):.2f}"]
    ]
    if combo_savings > 0:
        totals.append(["Combo savings", f"- Rs. {combo_savings:.2f}"])
    if special_savings > 0:
        totals.append(["Special-offer savings", f"- Rs. {special_savings:.2f}"])
    if other_discount > 0:
        totals.append(["Coupon / other discount", f"- Rs. {other_discount:.2f}"])
    totals.extend([
        ["Tax", f"Rs. {Decimal(str(order['tax_amount'])):.2f}"],
        ["Grand Total", f"Rs. {Decimal(str(order['total_amount'])):.2f}"]
    ])

    totals_table = Table(
        totals,
        colWidths=[55 * mm, 45 * mm],
        hAlign="RIGHT"
    )

    totals_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#dddddd")),
        ("PADDING", (0, 0), (-1, -1), 7),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#dcfce7")),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold")
    ]))

    story.append(totals_table)
    story.append(Spacer(1, 15))

    story.append(Paragraph(
        f"<b>Payment Method:</b> {escape(str(order.get('payment_method') or '').upper())}",
        styles["Normal"]
    ))

    story.append(Paragraph(
        f"<b>Payment Status:</b> {escape(str(order.get('payment_status') or '').upper())}",
        styles["Normal"]
    ))

    story.append(Spacer(1, 20))

    story.append(Paragraph(
        "Thank you for choosing KIYARA Dairy!",
        ParagraphStyle(
            "Footer",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#166534")
        )
    ))

    document.build(
        story,
        onFirstPage=_draw_kiyara_invoice_stamp,
        onLaterPages=_draw_kiyara_invoice_stamp,
    )

    buffer.seek(0)

    return buffer.getvalue(), order


def _send_order_emails(order_id, event_type="placed"):
    """
    Send the customer order confirmation with PDF invoice and the
    business order notification.

    Email errors are logged and must never interrupt a successfully
    placed order.
    """
    try:
        pdf_bytes, order = _build_order_invoice_pdf(order_id)

        host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
        port = int(os.getenv("MAIL_PORT", "587"))
        username = (os.getenv("MAIL_USERNAME") or "").strip()
        password = (os.getenv("MAIL_PASSWORD") or "").strip()
        bridge_url = (os.getenv("KIYARA_EMAIL_WEB_APP_URL") or "").strip()
        bridge_token = (os.getenv("KIYARA_API_TOKEN") or "").strip()
        sender = (
            os.getenv("MAIL_DEFAULT_SENDER") or username
            or "kiyaratonemilk@gmail.com"
        ).strip()
        use_ssl = (
            os.getenv("MAIL_USE_SSL", "0").strip() == "1" or port == 465
        )
        use_https_bridge = bool(bridge_url and bridge_token)

        if bool(bridge_url) != bool(bridge_token):
            raise RuntimeError(
                "KIYARA HTTPS email bridge configuration is incomplete. "
                "Check KIYARA_EMAIL_WEB_APP_URL and KIYARA_API_TOKEN."
            )

        if not use_https_bridge and (not username or not password or not sender):
            raise RuntimeError(
                "Order email SMTP configuration is incomplete. "
                "Check MAIL_USERNAME, MAIL_PASSWORD and MAIL_DEFAULT_SENDER."
            )

        order_number = str(order["order_number"])
        customer_email = str(order.get("customer_email") or "").strip()
        customer_name = (
            order.get("customer_name")
            or order.get("recipient_name")
            or "Customer"
        )

        if event_type == "stock_review":
            subject = f"Payment received - Order {order_number} under review"
            customer_text = (
                f"Hello {customer_name},\n\n"
                f"We received your payment for order {order_number}.\n"
                "Our team is checking product availability before confirming dispatch.\n"
                "We will update you shortly.\n\n"
                "Your invoice is attached.\n\nKIYARA Dairy"
            )
            business_text = (
                f"Payment received for order {order_number}.\n"
                "Stock availability requires manual review.\n"
                f"Customer: {customer_name}\n"
                f"Customer email: {customer_email or 'Not available'}\n"
                f"Total: Rs. {order['total_amount']}\n"
            )
        else:
            subject = f"Order confirmation - {order_number}"
            customer_text = (
                f"Hello {customer_name},\n\n"
                "Thank you for ordering from KIYARA Dairy.\n"
                f"Your order {order_number} has been placed successfully.\n"
                f"Order total: Rs. {order['total_amount']}\n\n"
                "Your PDF invoice is attached.\n"
                "You can track your order by logging into your account.\n\n"
                "Thank you,\nKIYARA Dairy"
            )
            business_text = (
                f"New order received: {order_number}\n"
                f"Customer: {customer_name}\n"
                f"Customer email: {customer_email or 'Not available'}\n"
                f"Phone: {order.get('recipient_phone')}\n"
                f"Total: Rs. {order['total_amount']}\n"
                f"Payment method: {order.get('payment_method')}\n"
                f"Payment status: {order.get('payment_status')}\n"
                f"Order status: {order.get('status')}\n"
            )

        context = ssl.create_default_context()

        def send_message(message, recipient_label):
            if use_https_bridge:
                body_part = (
                    message.get_body(preferencelist=("plain",))
                    if message.is_multipart()
                    else message
                )
                if body_part is None:
                    raise RuntimeError("Email plain-text body is missing.")

                payload = {
                    "token": bridge_token,
                    "to": str(message["To"]),
                    "subject": str(message["Subject"]),
                    "body": body_part.get_content(),
                }

                for part in message.iter_attachments():
                    filename = part.get_filename()
                    attachment_bytes = part.get_payload(decode=True)
                    if filename and attachment_bytes is not None:
                        import base64
                        payload["pdf_base64"] = base64.b64encode(
                            attachment_bytes
                        ).decode("ascii")
                        payload["pdf_filename"] = filename
                        break

                api_request = Request(
                    bridge_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )

                with urlopen(api_request, timeout=45) as response:
                    response_text = response.read().decode("utf-8")

                try:
                    result = json.loads(response_text)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(
                        "Email bridge returned an unexpected response."
                    ) from exc

                if result.get("success") is not True:
                    raise RuntimeError(
                        "Email bridge rejected the message: "
                        + str(result.get("error", "Unknown error"))
                    )

                current_app.logger.info(
                    "Order email accepted by HTTPS bridge: "
                    "order=%s recipient_type=%s",
                    order_number,
                    recipient_label
                )
                return

            if use_ssl:
                with smtplib.SMTP_SSL(
                    host, port, context=context, timeout=25
                ) as server:
                    server.login(username, password)
                    refused = server.send_message(message)
            else:
                with smtplib.SMTP(host, port, timeout=25) as server:
                    server.ehlo()
                    server.starttls(context=context)
                    server.ehlo()
                    server.login(username, password)
                    refused = server.send_message(message)

            if refused:
                raise RuntimeError(
                    f"SMTP refused the {recipient_label} recipient."
                )

            current_app.logger.info(
                "Order email accepted by SMTP: order=%s recipient_type=%s",
                order_number,
                recipient_label
            )

        # Try the customer and business recipients independently.
        if customer_email:
            try:
                customer_message = EmailMessage()
                customer_message["Subject"] = subject
                customer_message["From"] = sender
                customer_message["To"] = customer_email
                customer_message.set_content(customer_text)
                customer_message.add_attachment(
                    pdf_bytes,
                    maintype="application",
                    subtype="pdf",
                    filename=f"KIYARA-Invoice-{order_number}.pdf"
                )
                send_message(customer_message, "customer")
            except Exception:
                current_app.logger.exception(
                    "Customer order email failed: order=%s",
                    order_number
                )
        else:
            current_app.logger.error(
                "Customer order email skipped: no registered email on user "
                "record for order=%s",
                order_number
            )

        try:
            business_message = EmailMessage()
            business_message["Subject"] = f"KIYARA Dairy - {subject}"
            business_message["From"] = sender
            business_message["To"] = "kiyaratonemilk@gmail.com"
            business_message.set_content(business_text)
            send_message(business_message, "business")
        except Exception:
            current_app.logger.exception(
                "Business order email failed: order=%s",
                order_number
            )

    except Exception:
        current_app.logger.exception(
            "Could not generate/send order emails: order_id=%s",
            order_id
        )

# ============================================================
# SAFE REDIRECT HELPER
# ============================================================

def _safe_next_url(value):
    if (
        value
        and value.startswith("/")
        and not value.startswith("//")
    ):
        return value

    return None


def _send_customer_welcome_email_once(user_id):
    """Send welcome email once for a newly OTP-registered customer."""
    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                UPDATE customer_welcome_emails
                SET status='sending', error_message=NULL
                WHERE user_id=%s AND status='pending'
                """,
                (user_id,)
            )
            claimed = cur.rowcount

        db.commit()
    except Exception:
        db.rollback()
        app.logger.exception(
            "Could not claim welcome email for customer #%s", user_id
        )
        return

    if claimed != 1:
        return

    try:
        customer = query_one(
            """
            SELECT email, full_name
            FROM customer_welcome_emails
            WHERE user_id=%s
            LIMIT 1
            """,
            (user_id,)
        )

        if not customer:
            raise RuntimeError("Welcome email registration record not found.")

        subject = "Welcome to KIYARA Dairy!"
        body = f"""Hello {customer['full_name']},

Welcome to KIYARA Dairy!

Thank you for creating your account with us. We are delighted to have you as part of the KIYARA family.

You can now explore our fresh dairy products, manage your cart, place orders, and enjoy a convenient shopping experience.

We look forward to serving you!

Warm regards,
Team KIYARA Dairy
"""

        _send_password_reset_email(customer["email"], subject, body)

        execute(
            """
            UPDATE customer_welcome_emails
            SET status='sent', sent_at=NOW(), error_message=NULL
            WHERE user_id=%s AND status='sending'
            """,
            (user_id,)
        )

        app.logger.info(
            "Welcome email sent successfully for customer #%s", user_id
        )

    except Exception as exc:
        app.logger.exception(
            "Welcome email sending failed for customer #%s", user_id
        )
        try:
            execute(
                """
                UPDATE customer_welcome_emails
                SET status='failed', error_message=%s
                WHERE user_id=%s AND status='sending'
                """,
                (str(exc)[:2000], user_id)
            )
        except Exception:
            app.logger.exception(
                "Could not record welcome email failure for customer #%s",
                user_id
            )


# ============================================================
# LOGIN COMPLETION
# ============================================================



def _classify_website_review_sentiment(review_text, rating):
    """Free keyword-based sentiment classification for website reviews."""
    text = str(review_text or "").strip().lower()

    positive_words = (
        "good", "great", "excellent", "amazing", "awesome",
        "fresh", "love", "loved", "super", "nice", "best",
        "happy", "satisfied", "wonderful", "tasty",
        "bagundi", "bagundhi", "chala bagundi", "manchidi",
        "\u0c2c\u0c3e\u0c17\u0c41\u0c02\u0c26\u0c3f",
        "\u0c1a\u0c3e\u0c32\u0c3e \u0c2c\u0c3e\u0c17\u0c41\u0c02\u0c26\u0c3f",
        "\u0c2e\u0c02\u0c1a\u0c3f\u0c26\u0c3f",
        "\u0c2c\u0c3e\u0c17\u0c41\u0c28\u0c4d\u0c28\u0c3e\u0c2f\u0c3f",
        "\u0905\u091a\u094d\u091b\u093e",
        "\u0905\u091a\u094d\u091b\u0940",
        "\u092c\u0939\u0941\u0924 \u0905\u091a\u094d\u091b\u093e",
        "\u0936\u093e\u0928\u0926\u093e\u0930",
        "\u092c\u0922\u093c\u093f\u092f\u093e",
        "\u0905\u091a\u094d\u091b\u093e \u0932\u0917\u093e",
        "\u0905\u091a\u094d\u091b\u0940 \u0938\u0947\u0935\u093e"
    )

    negative_words = (
        "bad", "poor", "worst", "late", "damaged", "stale",
        "waste", "disappointed", "terrible", "unhappy",
        "not good", "not fresh", "bad service",
        "bagoledu", "baledu", "chedu", "nachaledu",
        "\u0c2c\u0c3e\u0c17\u0c4b\u0c32\u0c47\u0c26\u0c41",
        "\u0c2c\u0c3e\u0c17\u0c3e\u0c32\u0c47\u0c26\u0c41",
        "\u0c1a\u0c46\u0c21\u0c4d\u0c21\u0c26\u0c3f",
        "\u0c28\u0c1a\u0c4d\u0c1a\u0c32\u0c47\u0c26\u0c41",
        "\u0c1a\u0c46\u0c24\u0c4d\u0c24",
        "\u0c06\u0c32\u0c38\u0c4d\u0c2f\u0c02",
        "\u0c2a\u0c3e\u0c21\u0c48\u0c02\u0c26\u0c3f",
        "\u0916\u0930\u093e\u092c",
        "\u092c\u0947\u0915\u093e\u0930",
        "\u0905\u091a\u094d\u091b\u093e \u0928\u0939\u0940\u0902",
        "\u092a\u0938\u0902\u0926 \u0928\u0939\u0940\u0902",
        "\u092c\u093e\u0938\u0940",
        "\u0928\u093f\u0930\u093e\u0936",
        "\u0916\u0930\u093e\u092c \u0938\u0947\u0935\u093e"
    )

    has_positive = any(word in text for word in positive_words)
    has_negative = any(word in text for word in negative_words)

    if has_positive and has_negative:
        return "neutral"
    if has_positive:
        return "positive"
    if has_negative:
        return "negative"

    try:
        stars = int(rating)
    except (TypeError, ValueError):
        stars = 3

    if stars >= 4:
        return "positive"
    if stars <= 2:
        return "negative"
    return "neutral"




def _get_website_review_login_status(user_id):
    """Check active customer review eligibility without changing records."""
    return query_one(
        """
        SELECT
            EXISTS (
                SELECT 1
                FROM users u
                WHERE u.id = %s
                  AND u.role = 'customer'
                  AND u.is_active = 1
            ) AS has_active_customer,
            EXISTS (
                SELECT 1
                FROM website_experience_reviews r
                WHERE r.active_user_id = %s
                  AND r.is_deleted = 0
            ) AS has_active_review
        """,
        (user_id, user_id)
    )


def _finish_login(user_id, role, remember_me=False, send_welcome_email=False):
    session.clear()

    session.permanent = True

    if remember_me:
        session["_remember_me_30d"] = True

    session["user_id"] = int(user_id)

    if role == "customer":
        try:
            _send_birthday_greeting_once(user_id, source="login")
        except Exception:
            app.logger.exception(
                "Birthday login greeting fallback failed for customer #%s",
                user_id,
            )

        if send_welcome_email:
            try:
                _send_customer_welcome_email_once(user_id)
            except Exception:
                app.logger.exception(
                    "Welcome email helper failed for customer #%s", user_id
                )

        # Website review invitation eligibility; read-only database check.
        try:
            review_status = _get_website_review_login_status(user_id) or {}
            if (
                review_status.get("has_active_customer")
                and not review_status.get("has_active_review")
            ):
                session["website_review_prompt"] = True
        except Exception:
            # A review feature error must never prevent customer login.
            app.logger.exception(
                "Website review eligibility check failed for customer #%s",
                user_id
            )

    if role == "admin":
        return redirect(url_for("admin_dashboard"))

    if role == "delivery_partner":
        return redirect(url_for("delivery_partner_dashboard"))

    return redirect(url_for("user_dashboard"))


# ============================================================
# CUSTOMER REGISTRATION WITH EMAIL OTP
# ============================================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "GET":
        pending = (
            session.get("pending_registration")
            or {}
        )

        return render_template(
            "register.html",
            otp_sent=bool(pending.get("email")),
            otp_verified=bool(
                pending.get("otp_verified")
            ),
            pending_email=pending.get("email", ""),
            pending_name=pending.get("name", ""),
        )

    action = (
        request.form.get("action")
        or request.form.get("step")
        or ""
    ).strip().lower()

    submitted_email = (
        request.form.get("email") or ""
    ).strip().lower()

    name = (
        request.form.get("full_name")
        or request.form.get("username")
        or request.form.get("name")
        or ""
    ).strip()

    phone = (
        request.form.get("phone") or ""
    ).strip() or None

    def registration_page(pending=None):
        pending = (
            pending
            or session.get("pending_registration")
            or {}
        )

        return render_template(
            "register.html",
            otp_sent=bool(pending.get("email")),
            otp_verified=bool(
                pending.get("otp_verified")
            ),
            pending_email=pending.get("email", ""),
            pending_name=pending.get("name", ""),
        )

    # STEP 1: SEND OTP

    if action in (
        "send_otp",
        "resend_otp",
        "send-code",
        "send"
    ):

        if not name:
            flash(
                "Please enter your full name.",
                "danger"
            )

            return registration_page()

        if not re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+",
            submitted_email
        ):
            flash(
                "Please enter a valid email address.",
                "danger"
            )

            return registration_page()

        existing_user = query_one(
            """
            SELECT id
            FROM users
            WHERE email=%s
            LIMIT 1
            """,
            (submitted_email,)
        )

        if existing_user:
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "This email is already registered. Please log in.",
                "warning"
            )

            return redirect(
                url_for("login")
            )

        pending = (
            session.get("pending_registration")
            or {}
        )

        last_sent = (
            int(pending.get("sent_at", 0))
            if pending.get("email") == submitted_email
            else 0
        )

        now = int(
            datetime.utcnow().timestamp()
        )

        if last_sent and now - last_sent < 60:
            remaining = 60 - (now - last_sent)

            flash(
                f"Please wait {remaining} seconds before requesting another OTP.",
                "warning"
            )

            return registration_page(pending)

        otp = f"{secrets.randbelow(1000000):06d}"

        try:
            _send_otp_email(
                submitted_email,
                name,
                otp
            )

        except Exception:
            app.logger.exception(
                "Registration OTP email sending failed"
            )

            flash(
                "OTP email could not be sent. "
                "Please check your Gmail SMTP settings.",
                "danger"
            )

            return registration_page()

        session["pending_registration"] = {
            "email": submitted_email,
            "name": name,
            "phone": phone,
            "otp_hash": _otp_digest(
                submitted_email,
                otp
            ),
            "expires_at": now + 600,
            "sent_at": now,
            "attempts": 0,
            "otp_verified": False,
        }

        session.modified = True

        flash(
            "A 6-digit verification code has been sent to your email.",
            "success"
        )

        return registration_page(
            session["pending_registration"]
        )

    # STEP 2: VERIFY OTP

    if action in (
        "verify_otp",
        "verify"
    ):

        pending = session.get(
            "pending_registration"
        )

        if (
            not isinstance(pending, dict)
            or not pending.get("email")
        ):
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Your registration session expired. Please request a new OTP.",
                "warning"
            )

            return registration_page({})

        email = str(
            pending.get("email", "")
        ).strip().lower()

        if (
            submitted_email
            and submitted_email != email
        ):
            flash(
                "The submitted email does not match the email awaiting verification.",
                "danger"
            )

            return registration_page(pending)

        now = int(
            datetime.utcnow().timestamp()
        )

        if now > int(
            pending.get("expires_at", 0)
        ):
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Your OTP has expired. Please request a new verification code.",
                "warning"
            )

            return registration_page({})

        if pending.get("otp_verified"):
            flash(
                "Your email is already verified. Please create your password.",
                "success"
            )

            return registration_page(pending)

        attempts = int(
            pending.get("attempts", 0)
        )

        if attempts >= 5:
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Too many incorrect OTP attempts. Please request a new OTP.",
                "danger"
            )

            return registration_page({})

        otp = (
            request.form.get("otp") or ""
        ).strip()

        if not re.fullmatch(
            r"\d{6}",
            otp
        ):
            pending["attempts"] = attempts + 1

            session["pending_registration"] = pending
            session.modified = True

            flash(
                "Please enter a valid 6-digit OTP.",
                "danger"
            )

            return registration_page(pending)

        expected_hash = pending.get(
            "otp_hash",
            ""
        )

        supplied_hash = _otp_digest(
            email,
            otp
        )

        if (
            not isinstance(expected_hash, str)
            or not hmac.compare_digest(
                supplied_hash,
                expected_hash
            )
        ):
            pending["attempts"] = attempts + 1

            session["pending_registration"] = pending
            session.modified = True

            flash(
                "Incorrect OTP. Please check your email and try again.",
                "danger"
            )

            return registration_page(pending)

        pending["otp_verified"] = True
        pending["otp_verified_at"] = now

        session["pending_registration"] = pending
        session.modified = True

        flash(
            "Email verified successfully. Now create your password.",
            "success"
        )

        return registration_page(pending)

    # STEP 3: CREATE ACCOUNT

    if action in (
        "create_account",
        "verify_otp_and_create"
    ):

        pending = session.get(
            "pending_registration"
        )

        if (
            not isinstance(pending, dict)
            or not pending.get("email")
        ):
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Your registration session expired. Please request a new OTP.",
                "warning"
            )

            return registration_page({})

        email = str(
            pending.get("email", "")
        ).strip().lower()

        if (
            submitted_email
            and submitted_email != email
        ):
            flash(
                "The submitted email does not match your verified email.",
                "danger"
            )

            return registration_page(pending)

        now = int(
            datetime.utcnow().timestamp()
        )

        if now > int(
            pending.get("expires_at", 0)
        ):
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Your verification session expired. Please request a new OTP.",
                "warning"
            )

            return registration_page({})

        if not pending.get("otp_verified"):
            flash(
                "Please verify your email OTP before creating a password.",
                "warning"
            )

            return registration_page(pending)

        password = (
            request.form.get("password") or ""
        )

        confirm_password = (
            request.form.get("confirm_password") or ""
        )

        if len(password) < 8:
            flash(
                "Password must contain at least 8 characters.",
                "danger"
            )

            return registration_page(pending)

        if len(password) > 128:
            flash(
                "Password must be 128 characters or fewer.",
                "danger"
            )

            return registration_page(pending)

        if password != confirm_password:
            flash(
                "Password and confirm password do not match.",
                "danger"
            )

            return registration_page(pending)

        verified_name = (
            pending.get("name") or ""
        ).strip()

        verified_phone = (
            pending.get("phone") or None
        )

        if not verified_name:
            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Registration details are missing. Please start again.",
                "danger"
            )

            return registration_page({})

        db = get_db()

        try:
            with db.cursor() as cur:

                cur.execute(
                    """
                    SELECT id
                    FROM users
                    WHERE email=%s
                    LIMIT 1
                    """,
                    (email,)
                )

                if cur.fetchone():
                    db.rollback()

                    session.pop(
                        "pending_registration",
                        None
                    )

                    flash(
                        "This email is already registered. Please log in.",
                        "warning"
                    )

                    return redirect(
                        url_for("login")
                    )

                cur.execute(
                    """
                    INSERT INTO users
                        (
                            full_name,
                            email,
                            phone,
                            password_hash,
                            role
                        )
                    VALUES (%s, %s, %s, %s, 'customer')
                    """,
                    (
                        verified_name,
                        email,
                        verified_phone,
                        generate_password_hash(password),
                    )
                )

                user_id = cur.lastrowid

                cur.execute(
                    """
                    INSERT INTO customer_welcome_emails
                        (user_id, email, full_name, status)
                    VALUES (%s, %s, %s, 'pending')
                    """,
                    (user_id, email, verified_name)
                )

                cur.execute(
                    "INSERT INTO carts (user_id) VALUES (%s)",
                    (user_id,)
                )

                cur.execute(
                    "INSERT INTO wishlists (user_id) VALUES (%s)",
                    (user_id,)
                )

            db.commit()

            session.pop(
                "pending_registration",
                None
            )

            flash(
                "Your KIYARA Dairy account was created successfully. Please log in.",
                "success"
            )

            return redirect(
                url_for("login")
            )

        except pymysql.err.IntegrityError:
            db.rollback()

            app.logger.exception(
                "Registration database integrity error"
            )

            flash(
                "This email or phone number is already registered.",
                "danger"
            )

            return registration_page(pending)

        except Exception:
            db.rollback()

            app.logger.exception(
                "Customer account creation failed"
            )

            flash(
                "Account creation failed. Please try again.",
                "danger"
            )

            return registration_page(pending)

    flash(
        "Invalid registration request. Please start again.",
        "danger"
    )

    return registration_page()




# ============================================================
# PASSWORD RESET EMAIL AND TOKEN HELPERS
# ============================================================

def _send_password_reset_email(email, subject, body):
    """Send password reset email through HTTPS bridge, with local SMTP fallback."""

    bridge_url = (os.getenv("KIYARA_EMAIL_WEB_APP_URL") or "").strip()
    bridge_token = (os.getenv("KIYARA_API_TOKEN") or "").strip()

    if bool(bridge_url) != bool(bridge_token):
        raise RuntimeError(
            "KIYARA HTTPS email bridge configuration is incomplete."
        )

    message = EmailMessage()
    message["Subject"] = subject
    message["To"] = email
    message.set_content(body)

    if bridge_url and bridge_token:
        payload = {
            "token": bridge_token,
            "to": email,
            "subject": subject,
            "body": body,
        }

        api_request = Request(
            bridge_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urlopen(api_request, timeout=45) as response:
                response_text = response.read().decode("utf-8")

            result = json.loads(response_text)

        except HTTPError as exc:
            current_app.logger.error(
                "Password reset email bridge HTTP error: status=%s",
                exc.code,
            )
            raise RuntimeError(
                "Password reset email bridge request failed."
            ) from exc

        except (URLError, TimeoutError, OSError) as exc:
            current_app.logger.error(
                "Password reset email bridge connection failed: %s",
                type(exc).__name__,
            )
            raise RuntimeError(
                "Password reset email bridge is unreachable."
            ) from exc

        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "Password reset email bridge returned an invalid response."
            ) from exc

        if not isinstance(result, dict) or result.get("success") is not True:
            error_message = (
                result.get("error", "Unknown bridge error")
                if isinstance(result, dict)
                else "Invalid bridge response"
            )
            raise RuntimeError(
                "Password reset email bridge rejected the message: "
                + str(error_message)
            )

        current_app.logger.info(
            "Password reset OTP email accepted by HTTPS bridge."
        )
        return True

    # Local development fallback: retain the existing SMTP behavior.
    host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
    port = int(os.getenv("MAIL_PORT", "587"))
    username = (os.getenv("MAIL_USERNAME") or "").strip()
    password = (os.getenv("MAIL_PASSWORD") or "").strip()
    sender = (
        os.getenv("MAIL_DEFAULT_SENDER") or username
    ).strip()

    if not all([username, password, sender]):
        raise RuntimeError(
            "Password reset email service is not configured."
        )

    message["From"] = sender

    context = ssl.create_default_context()
    use_ssl = (
        os.getenv("MAIL_USE_SSL", "0").strip() == "1"
        or port == 465
    )

    if use_ssl:
        with smtplib.SMTP_SSL(
            host, port, context=context, timeout=20
        ) as server:
            server.login(username, password)
            refused = server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            refused = server.send_message(message)

    if refused:
        raise RuntimeError(
            "SMTP refused the password reset email recipient."
        )

    current_app.logger.info(
        "Password reset OTP email accepted by local SMTP."
    )
    return True

def _password_reset_serializer():
    return URLSafeTimedSerializer(
        app.config["SECRET_KEY"],
        salt="kiyara-password-reset-v1"
    )


def _password_fingerprint(password_hash):
    return hashlib.sha256(
        str(password_hash or "").encode("utf-8")
    ).hexdigest()


def _password_reset_otp_email(email, name, otp):
    _send_password_reset_email(
        email,
        "KIYARA Dairy - Password Reset Verification Code",
        (
            f"Hello {name},\n\n"
            f"Your KIYARA Dairy password reset OTP is: {otp}\n\n"
            "This OTP expires in 10 minutes.\n"
            "You have a maximum of 5 verification attempts.\n"
            "Do not share this code with anyone.\n\n"
            "If you did not request this, please ignore this email.\n\n"
            "KIYARA Dairy"
        )
    )


def _password_reset_link_email(email, name, reset_url):
    _send_password_reset_email(
        email,
        "KIYARA Dairy - Reset Your Password",
        (
            f"Hello {name},\n\n"
            "Your email verification was successful.\n\n"
            f"Use this secure link to reset your password:\n{reset_url}\n\n"
            "This link expires in 15 minutes and can only be used once.\n"
            "If you did not request this, please ignore this email.\n\n"
            "KIYARA Dairy"
        )
    )


# ============================================================
# FORGOT PASSWORD - EMAIL OTP VERIFICATION
# ============================================================

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():

    if request.method == "GET":
        pending = session.get("password_reset_otp") or {}
        return render_template(
            "reset_password.html",
            mode="verify" if pending.get("show_verify") else "send",
            email=pending.get("email", "")
        )

    action = (request.form.get("action") or "send").strip().lower()
    email = (request.form.get("email") or "").strip().lower()

    if not email or len(email) > 254 or not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+", email
    ):
        flash("Please enter a valid email address.", "danger")
        return render_template("reset_password.html", mode="send", email=email)

    if action in ("send", "resend"):

        previous = session.get("password_reset_otp") or {}

        if (
            action == "resend"
            and previous.get("email") == email
            and int(time.time()) - int(previous.get("sent_at", 0)) < 60
        ):
            flash("Please wait 60 seconds before requesting another OTP.", "warning")
            return render_template(
                "reset_password.html", mode="verify", email=email
            )

        user = query_one(
            "SELECT id, full_name, email FROM users WHERE email=%s AND is_active=1",
            (email,)
        )

        otp = f"{secrets.randbelow(1000000):06d}"

        session["password_reset_otp"] = {
            "email": email,
            "user_id": int(user["id"]) if user else None,
            "eligible": bool(user),
            "digest": _otp_digest(email, otp),
            "expires_at": int(time.time()) + 600,
            "attempts": 0,
            "sent_at": int(time.time()),
            "show_verify": True
        }

        if user:
            try:
                _password_reset_otp_email(
                    email,
                    user.get("full_name") or "KIYARA Customer",
                    otp
                )
            except Exception:
                app.logger.exception("Password reset OTP email could not be sent.")
                session.pop("password_reset_otp", None)
                flash("We could not send the verification email. Please try again later.", "danger")
                return render_template(
                    "reset_password.html", mode="send", email=email
                )

        flash(
            "If an active account exists for this email, a verification code has been sent.",
            "success"
        )
        return render_template(
            "reset_password.html", mode="verify", email=email
        )

    if action == "verify":

        pending = session.get("password_reset_otp") or {}

        if (
            not pending
            or pending.get("email") != email
            or int(time.time()) > int(pending.get("expires_at", 0))
        ):
            session.pop("password_reset_otp", None)
            flash("Your OTP session expired. Please request a new code.", "danger")
            return render_template(
                "reset_password.html", mode="send", email=email
            )

        attempts = int(pending.get("attempts", 0)) + 1
        pending["attempts"] = attempts
        session["password_reset_otp"] = pending

        supplied_otp = (request.form.get("otp") or "").strip()

        valid = (
            attempts <= 5
            and bool(pending.get("eligible"))
            and re.fullmatch(r"[0-9]{6}", supplied_otp) is not None
            and hmac.compare_digest(
                pending.get("digest", ""),
                _otp_digest(email, supplied_otp)
            )
        )

        if not valid:
            if attempts >= 5:
                session.pop("password_reset_otp", None)
                flash("Maximum OTP attempts reached. Please request a new code.", "danger")
                return render_template(
                    "reset_password.html", mode="send", email=email
                )

            flash("Invalid verification code. Please try again.", "danger")
            return render_template(
                "reset_password.html", mode="verify", email=email
            )

        user = query_one(
            "SELECT id, full_name, email, password_hash FROM users WHERE id=%s AND email=%s AND is_active=1",
            (pending["user_id"], email)
        )

        session.pop("password_reset_otp", None)

        if not user or not user.get("password_hash"):
            flash("Unable to verify this account. Please start again.", "danger")
            return render_template(
                "reset_password.html", mode="send", email=""
            )

        token = _password_reset_serializer().dumps({
            "uid": int(user["id"]),
            "email": email,
            "fingerprint": _password_fingerprint(user["password_hash"])
        })

        reset_url = url_for(
            "reset_password",
            token=token,
            _external=True
        )

        try:
            _password_reset_link_email(
                email,
                user.get("full_name") or "KIYARA Customer",
                reset_url
            )
        except Exception:
            app.logger.exception("Password reset link email could not be sent.")
            flash("Verification succeeded, but we could not send the reset link. Please start again.", "danger")
            return render_template(
                "reset_password.html", mode="send", email=email
            )

        flash("Email verified. If your account is eligible, a password reset link has been sent.", "success")
        return redirect(url_for("login"))

    flash("Invalid password reset request.", "danger")
    return redirect(url_for("forgot_password"))


# ============================================================
# RESET PASSWORD - SECURE EMAIL LINK
# ============================================================

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):

    try:
        data = _password_reset_serializer().loads(
            token,
            max_age=900
        )
    except SignatureExpired:
        flash("This password reset link has expired. Please request a new one.", "danger")
        return redirect(url_for("forgot_password"))
    except BadSignature:
        flash("This password reset link is invalid.", "danger")
        return redirect(url_for("forgot_password"))

    user = query_one(
        "SELECT id, email, password_hash FROM users WHERE id=%s AND email=%s AND is_active=1",
        (data.get("uid"), data.get("email"))
    )

    if (
        not user
        or not user.get("password_hash")
        or not hmac.compare_digest(
            _password_fingerprint(user["password_hash"]),
            str(data.get("fingerprint", ""))
        )
    ):
        flash("This password reset link is invalid or has already been used.", "danger")
        return redirect(url_for("forgot_password"))

    if request.method == "GET":
        return render_template(
            "reset_password.html",
            mode="reset",
            token=token
        )

    password = request.form.get("password") or ""
    confirm_password = request.form.get("confirm_password") or ""

    if len(password) < 8:
        flash("Password must contain at least 8 characters.", "danger")
        return render_template(
            "reset_password.html", mode="reset", token=token
        )

    if len(password) > 128:
        flash("Password must be 128 characters or fewer.", "danger")
        return render_template(
            "reset_password.html", mode="reset", token=token
        )

    if password != confirm_password:
        flash("Password and confirm password do not match.", "danger")
        return render_template(
            "reset_password.html", mode="reset", token=token
        )

    new_hash = generate_password_hash(password)

    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                UPDATE users
                SET password_hash=%s
                WHERE id=%s
                  AND email=%s
                  AND password_hash=%s
                  AND is_active=1
                """,
                (
                    new_hash,
                    user["id"],
                    user["email"],
                    user["password_hash"]
                )
            )

            updated = cur.rowcount

        if updated != 1:
            db.rollback()
            flash("This reset link is invalid or has already been used.", "danger")
            return redirect(url_for("forgot_password"))

        db.commit()

    except Exception:
        db.rollback()
        app.logger.exception("Password reset database update failed.")
        flash("We could not update your password. Please try again.", "danger")
        return render_template(
            "reset_password.html", mode="reset", token=token
        )

    session.pop("password_reset_otp", None)
    flash("Your password has been changed successfully. Please log in with your new password.", "success")
    return redirect(url_for("login"))



# ============================================================
# LOGIN
# ============================================================

@app.route("/login", methods=["GET", "POST"])
def login():

    # If already logged in, redirect to the correct dashboard.
    if g.user:
        if g.user["role"] == "admin":
            return redirect(url_for("admin_dashboard"))

        if g.user["role"] == "delivery_partner":
            return redirect(url_for("delivery_partner_dashboard"))

        return redirect(url_for("user_dashboard"))

    if request.method == "POST":

        email = (
            request.form.get("email", "")
        ).strip().lower()

        password = (
            request.form.get("password", "")
        )

        user = query_one(
            """
            SELECT
                id,
                password_hash,
                is_active,
                role
            FROM users
            WHERE email=%s
            """,
            (email,)
        )

        if (
            user
            and user["is_active"]
            and user.get("password_hash")
            and check_password_hash(
                user["password_hash"],
                password
            )
        ):

            execute(
                """
                UPDATE users
                SET last_login_at=NOW()
                WHERE id=%s
                """,
                (user["id"],)
            )

            flash(
                "Welcome back to KIYARA Dairy!",
                "success"
            )

            return _finish_login(
                user["id"],
                user["role"],
                remember_me=(request.form.get("remember_me") == "1"),
                send_welcome_email=True
            )

        flash(
            "Incorrect email or password, or account is inactive.",
            "danger"
        )

    return render_template(
        "login.html",
        google_login_url=(
            url_for("google_login")
            if GOOGLE_OAUTH_ENABLED
            else "#"
        )
    )


# ============================================================
# GOOGLE LOGIN
# ============================================================

@app.get("/account/connect-google")
@login_required
def connect_google_account():
    """Let a signed-in customer link the Google account matching their KIYARA email."""
    if g.user.get("role") != "customer":
        abort(403)

    if not GOOGLE_OAUTH_ENABLED:
        flash(
            "Google account linking is not configured. Please contact support.",
            "warning"
        )
        return redirect(url_for("profile"))

    # A KIYARA session is required. The callback also checks the same user
    # and exact verified email before saving any Google profile photo.
    session.pop("google_link_started_at", None)
    session["google_link_user_id"] = int(g.user["id"])
    session["google_link_started_at"] = int(datetime.utcnow().timestamp())
    session.modified = True

    redirect_uri = url_for("google_callback", _external=True)
    return oauth.google.authorize_redirect(redirect_uri)


@app.get("/login/google")
def google_login():

    # A regular Google sign-in must never inherit a pending account-link action.
    session.pop("google_link_user_id", None)
    session.pop("google_link_started_at", None)

    if not GOOGLE_OAUTH_ENABLED:
        flash(
            "Google login is not configured yet. Add Google OAuth credentials to .env.",
            "warning"
        )

        return redirect(
            url_for("login")
        )

    redirect_uri = url_for(
        "google_callback",
        _external=True
    )

    return oauth.google.authorize_redirect(
        redirect_uri
    )


# ============================================================
# GOOGLE OAUTH CALLBACK
# ============================================================

@app.get("/login/google/callback")
def google_callback():

    if not GOOGLE_OAUTH_ENABLED:
        flash(
            "Google login is not available.",
            "warning"
        )

        return redirect(
            url_for("login")
        )

    try:
        token = (
            oauth.google.authorize_access_token()
        )

        userinfo = (
            token.get("userinfo")
            or oauth.google.userinfo()
        )

        email = (
            userinfo.get("email") or ""
        ).strip().lower()

        name = (
            userinfo.get("name")
            or userinfo.get("given_name")
            or "KIYARA Customer"
        ).strip()

        picture = userinfo.get("picture")

        if (
            not email
            or not userinfo.get("email_verified")
        ):
            flash(
                "Google did not provide a verified email address.",
                "danger"
            )

            return redirect(
                url_for("login")
            )

        # ACCOUNT-LINK FLOW: this is separate from ordinary Google login.
        # Only the currently signed-in customer may link the same verified email.
        link_user_id = session.get("google_link_user_id")
        if link_user_id:
            link_started_at = int(session.get("google_link_started_at") or 0)
            session.pop("google_link_user_id", None)
            session.pop("google_link_started_at", None)
            session.modified = True

            if (
                not g.user
                or g.user.get("role") != "customer"
                or int(g.user["id"]) != int(link_user_id)
                or not link_started_at
                or int(datetime.utcnow().timestamp()) - link_started_at > 600
            ):
                flash(
                    "Your Google account-link session expired. Please try again.",
                    "warning"
                )
                return redirect(url_for("profile") if g.user else url_for("login"))

            if email != (g.user.get("email") or "").strip().lower():
                flash(
                    "Please choose the Google account that uses the same email address as your KIYARA account.",
                    "danger"
                )
                return redirect(url_for("profile"))

            if picture and not g.user.get("profile_image_url"):
                execute(
                    """
                    UPDATE users
                    SET profile_image_url=%s
                    WHERE id=%s
                      AND (profile_image_url IS NULL OR profile_image_url='')
                    """,
                    (picture, g.user["id"])
                )
                flash(
                    "Google profile photo connected successfully!",
                    "success"
                )
            elif g.user.get("profile_image_url"):
                flash(
                    "Your existing KIYARA profile photo was kept unchanged.",
                    "info"
                )
            else:
                flash(
                    "Google did not provide a profile photo. Your first-letter avatar will remain.",
                    "info"
                )

            return redirect(url_for("profile"))

        user = query_one(
            """
            SELECT
                id,
                role,
                is_active,
                profile_image_url,
                date_of_birth
            FROM users
            WHERE email=%s
            """,
            (email,)
        )

        if user:

            if not user["is_active"]:
                flash(
                    "This account is inactive. Please contact support.",
                    "danger"
                )

                return redirect(
                    url_for("login")
                )

            if (
                picture
                and not user.get("profile_image_url")
            ):
                execute(
                    """
                    UPDATE users
                    SET profile_image_url=%s
                    WHERE id=%s
                    """,
                    (picture, user["id"])
                )

            execute(
                """
                UPDATE users
                SET last_login_at=NOW()
                WHERE id=%s
                """,
                (user["id"],)
            )

            flash(
                "Signed in with Google successfully.",
                "success"
            )

            return _finish_login(
                user["id"],
                user["role"]
            )

        # Create a new Google customer account.
        random_password = secrets.token_urlsafe(48)

        db = get_db()

        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO users
                    (
                        full_name,
                        email,
                        password_hash,
                        role,
                        profile_image_url
                    )
                VALUES (%s, %s, %s, 'customer', %s)
                """,
                (
                    name,
                    email,
                    generate_password_hash(random_password),
                    picture
                )
            )

            user_id = cur.lastrowid

            cur.execute(
                "INSERT INTO carts (user_id) VALUES (%s)",
                (user_id,)
            )

            cur.execute(
                "INSERT INTO wishlists (user_id) VALUES (%s)",
                (user_id,)
            )

        db.commit()

        flash(
            "Your KIYARA account was created using Google.",
            "success"
        )

        return _finish_login(
            user_id,
            "customer"
        )

    except Exception:
        if "db" in g:
            get_db().rollback()

        app.logger.exception(
            "Google OAuth sign-in failed"
        )

        flash(
            "Google login failed. Please try again.",
            "danger"
        )

        return redirect(
            url_for("login")
        )


# ============================================================

# ============================================================
# CUSTOMER LOCATION LOOKUP
# One-time GPS reverse lookup. No database storage.
# ============================================================

_KIYARA_LOCATION_LOCK = threading.Lock()
_KIYARA_LOCATION_CACHE = {}
_KIYARA_LOCATION_LAST_REQUEST = 0.0


@app.post("/api/customer/location")
@login_required
def kiyara_customer_location_lookup():
    global _KIYARA_LOCATION_LAST_REQUEST

    if not g.user or g.user.get("role") != "customer":
        return jsonify({"error": "Customer access required."}), 403

    payload = request.get_json(silent=True) or {}

    try:
        latitude = float(payload.get("latitude"))
        longitude = float(payload.get("longitude"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid location coordinates."}), 400

    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return jsonify({"error": "Location coordinates are out of range."}), 400

    # Rounded coordinates are used only as a temporary in-memory cache key.
    cache_key = (round(latitude, 4), round(longitude, 4))
    now = time.time()

    cached = _KIYARA_LOCATION_CACHE.get(cache_key)
    if cached and now - cached["time"] < 3600:
        return jsonify(cached["data"])

    try:
        with _KIYARA_LOCATION_LOCK:
            # Recheck after acquiring the lock to avoid duplicate lookups.
            cached = _KIYARA_LOCATION_CACHE.get(cache_key)
            now = time.time()

            if cached and now - cached["time"] < 3600:
                return jsonify(cached["data"])

            elapsed = time.monotonic() - _KIYARA_LOCATION_LAST_REQUEST
            if elapsed < 1.1:
                time.sleep(1.1 - elapsed)

            lookup_url = (
                "https://nominatim.openstreetmap.org/reverse"
                f"?lat={latitude:.6f}"
                f"&lon={longitude:.6f}"
                "&format=jsonv2&addressdetails=1&zoom=18"
            )

            contact = (
                os.getenv("SUPPORT_EMAIL")
                or os.getenv("MAIL_DEFAULT_SENDER")
                or "KIYARA Dairy website contact page"
            )

            lookup_request = Request(
                lookup_url,
                headers={
                    "User-Agent": f"KIYARA-Dairy/1.0 ({contact})",
                    "Accept": "application/json",
                    "Accept-Language": "en"
                }
            )

            _KIYARA_LOCATION_LAST_REQUEST = time.monotonic()

            with urlopen(lookup_request, timeout=12) as response:
                result = json.loads(response.read().decode("utf-8"))

            address = result.get("address") or {}

            def first_address_value(keys):
                for key in keys:
                    value = address.get(key)
                    if value and str(value).strip():
                        return str(value).strip()
                return ""

            street = first_address_value([
                "road", "pedestrian", "residential",
                "footway", "path", "cycleway"
            ])

            area = first_address_value([
                "neighbourhood", "suburb", "quarter",
                "city_district", "borough", "village",
                "town", "city", "municipality"
            ])

            city = first_address_value([
                "city", "town", "village",
                "municipality", "county"
            ])

            state = first_address_value(["state"])

            primary_parts = []
            for value in (street, area):
                if value and value.casefold() not in [
                    item.casefold() for item in primary_parts
                ]:
                    primary_parts.append(value)

            if not primary_parts:
                fallback = city or str(result.get("name") or "").strip()
                if fallback:
                    primary_parts.append(fallback)

            secondary_parts = []
            for value in (city, state):
                if value and value.casefold() not in [
                    item.casefold() for item in primary_parts + secondary_parts
                ]:
                    secondary_parts.append(value)

            if not primary_parts:
                return jsonify({"error": "No readable address was found."}), 404

            response_data = {
                "primary": ", ".join(primary_parts),
                "secondary": ", ".join(secondary_parts)
            }

            _KIYARA_LOCATION_CACHE[cache_key] = {
                "time": time.time(),
                "data": response_data
            }

            # Keep temporary memory usage bounded.
            if len(_KIYARA_LOCATION_CACHE) > 500:
                oldest_key = min(
                    _KIYARA_LOCATION_CACHE,
                    key=lambda key: _KIYARA_LOCATION_CACHE[key]["time"]
                )
                _KIYARA_LOCATION_CACHE.pop(oldest_key, None)

            return jsonify(response_data)

    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        current_app.logger.warning(
            "Customer location lookup failed.",
            exc_info=True
        )
        return jsonify({"error": "Location service is temporarily unavailable."}), 502



# USER DASHBOARD
# IMPORTANT: TEMPLATE IS templates/user/user_dashboard.html
# ============================================================

@app.get("/user-dashboard")
@login_required
def user_dashboard():
    # Admin users should not access the customer dashboard.
    if g.user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))

    user_id = g.user["id"]

    # 1. Active product categories
    categories = query_all(
        """
        SELECT id, name, slug, image_url
        FROM categories
        WHERE is_active = 1
        ORDER BY display_order ASC, name ASC
        LIMIT 8
        """
    )

    # 2. Featured products
    featured_products = query_all(
        """
        SELECT
            p.*,
            c.name AS category_name
        FROM products p
        JOIN categories c ON c.id = p.category_id
        WHERE p.is_active = 1
          AND p.is_featured = 1
        ORDER BY p.created_at DESC
        LIMIT 8
        """
    )

    # Customer wishlist IDs for featured product heart states.
    wishlist_product_ids = set()
    if g.user.get("role") == "customer":
        saved_wishlist = query_one(
            "SELECT id FROM wishlists WHERE user_id=%s",
            (user_id,)
        )
        if saved_wishlist:
            saved_rows = query_all(
                "SELECT product_id FROM wishlist_items WHERE wishlist_id=%s",
                (saved_wishlist["id"],)
            )
            wishlist_product_ids = {
                int(row["product_id"]) for row in saved_rows
            }

    # 2A. Best sellers: count quantities from delivered orders only.
    best_sellers = query_all(
        """
        SELECT
            p.*,
            c.name AS category_name,
            sales.units_sold,
            sales.order_count
        FROM (
            SELECT
                oi.product_id,
                SUM(oi.quantity) AS units_sold,
                COUNT(DISTINCT o.id) AS order_count
            FROM order_items oi
            JOIN orders o ON o.id = oi.order_id
            WHERE o.status = 'delivered'
              AND oi.product_id IS NOT NULL
            GROUP BY oi.product_id
        ) sales
        JOIN products p ON p.id = sales.product_id
        JOIN categories c ON c.id = p.category_id
        WHERE p.is_active = 1
        ORDER BY sales.units_sold DESC,
                 sales.order_count DESC,
                 p.created_at DESC
        LIMIT 6
        """
    )

    # 2B. Customer favorites: real wishlist save counts.
    customer_favorites = query_all(
        """
        SELECT
            p.*,
            c.name AS category_name,
            favorites.wishlist_count
        FROM (
            SELECT
                product_id,
                COUNT(*) AS wishlist_count
            FROM wishlist_items
            GROUP BY product_id
        ) favorites
        JOIN products p ON p.id = favorites.product_id
        JOIN categories c ON c.id = p.category_id
        WHERE p.is_active = 1
        ORDER BY favorites.wishlist_count DESC,
                 p.created_at DESC
        LIMIT 6
        """
    )

    # If no products are manually featured, show latest active products.
    if not featured_products:
        featured_products = query_all(
            """
            SELECT
                p.*,
                c.name AS category_name
            FROM products p
            JOIN categories c ON c.id = p.category_id
            WHERE p.is_active = 1
            ORDER BY p.created_at DESC
            LIMIT 8
            """
        )

    # 3. Order statistics for the logged-in customer
    order_stats = query_one(
        """
        SELECT
            COUNT(*) AS total_orders,
            COALESCE(
                SUM(CASE WHEN status = 'delivered' THEN 1 ELSE 0 END),
                0
            ) AS delivered_orders
        FROM orders
        WHERE user_id = %s
        """,
        (user_id,)
    )

    # Safe defaults when the customer has no orders
    if not order_stats:
        order_stats = {
            "total_orders": 0,
            "delivered_orders": 0
        }

    # 4. Recent orders
    recent_orders = query_all(
        """
        SELECT
            id,
            order_number,
            placed_at,
            total_amount,
            status
        FROM orders
        WHERE user_id = %s
        ORDER BY placed_at DESC
        LIMIT 5
        """,
        (user_id,)
    )

    # 5. Latest active products
    latest_products = query_all(
        """
        SELECT
            p.*,
            c.name AS category_name
        FROM products p
        JOIN categories c ON c.id = p.category_id
        WHERE p.is_active = 1
        ORDER BY p.created_at DESC
        LIMIT 8
        """
    )

    # 6. Current admin-published offers (new table is added by migration).
    offers = query_all(
        """
        SELECT id, title, description, offer_type, discount_type,
               discount_value, image_url, starts_at, ends_at
        FROM offers
        WHERE is_active=1
          AND archived_at IS NULL
          AND (starts_at IS NULL OR starts_at <= NOW())
          AND (ends_at IS NULL OR ends_at >= NOW())
        ORDER BY created_at DESC
        LIMIT 6
        """
    )

    for offer in offers:
        offer["items"] = query_all(
            """SELECT oi.product_id,oi.quantity,p.name,p.price,p.unit_label,p.image_url
               FROM offer_items oi JOIN products p ON p.id=oi.product_id
               WHERE oi.offer_id=%s AND p.is_active=1 ORDER BY p.name""",
            (offer["id"],)
        ) if offer["offer_type"] == "combo" else []
        offer["combo_subtotal"] = sum(
            (Decimal(str(x["price"])) * int(x["quantity"]) for x in offer["items"]),
            Decimal("0.00")
        ).quantize(Decimal("0.01"))
        offer["combo_discount"] = _combo_discount_amount(
            offer["combo_subtotal"], offer["discount_type"], offer["discount_value"]
        ) if offer["offer_type"] == "combo" else Decimal("0.00")
        offer["combo_price"] = max(Decimal("0.00"), offer["combo_subtotal"] - offer["combo_discount"]).quantize(Decimal("0.01"))
        offer["is_available"] = offer["offer_type"] != "combo" or len(offer["items"]) >= 2

    unread_notifications = query_one(
        "SELECT COUNT(*) AS n FROM notifications WHERE user_id=%s AND is_read=0",
        (user_id,)
    )

    _attach_special_offer_badges(
        featured_products + best_sellers + customer_favorites + latest_products
    )

    _attach_special_offer_badges(
        featured_products + best_sellers + customer_favorites + latest_products
    )

    return render_template(
        "user/user_dashboard.html",
        categories=categories,
        featured_products=featured_products,
        best_sellers=best_sellers,
        customer_favorites=customer_favorites,
        wishlist_product_ids=wishlist_product_ids,
        order_stats=order_stats,
        recent_orders=recent_orders,
        latest_products=latest_products,
        offers=offers,
        unread_notifications=(unread_notifications or {}).get("n", 0)
    )
# ============================================================
# ADMIN ADD PRODUCT PAGE
# ============================================================

@app.route("/admin/products/add", methods=["GET"])
@admin_required
def admin_add_product():

    categories = query_all(
        """
        SELECT id, name
        FROM categories
        WHERE is_active=1
        ORDER BY name
        """
    )

    return render_template(
        "admin/add_product.html",
        categories=categories
    )
# ============================================================
# LOGOUT
# ============================================================

@app.post("/logout")
@login_required
def logout():

    session.clear()

    flash(
        "You have been logged out.",
        "success"
    )

    return redirect(
        url_for("index")
    )


# ============================================================
# COMBO OFFER HELPERS
# ============================================================

def _combo_discount_amount(subtotal, discount_type, discount_value):
    """Calculate one combo discount using current product selling prices."""
    subtotal = Decimal(str(subtotal)).quantize(Decimal("0.01"))
    value = Decimal(str(discount_value))
    if discount_type == "percentage":
        amount = subtotal * value / Decimal("100")
    else:
        amount = value
    return min(amount, subtotal).quantize(Decimal("0.01"))


# ============================================================
# SPECIAL OFFER DISCOUNT HELPERS
# ============================================================

def _calculate_special_discount_summary(items, offers, reserved_qty=None):
    """
    Pure special-offer calculation.
    Uses supplied cart items and offer rows; performs no database queries.
    """
    reserved_qty = reserved_qty or {}

    cart_by_product = {
        int(item["product_id"]): item
        for item in items
    }

    best_by_product = {}

    for offer in offers:
        product_id = int(offer["product_id"])
        cart_item = cart_by_product.get(product_id)

        if not cart_item:
            continue

        cart_quantity = int(cart_item["quantity"])
        reserved_quantity = int(reserved_qty.get(product_id, 0))
        eligible_quantity = cart_quantity - reserved_quantity

        if eligible_quantity <= 0:
            continue

        unit_price = Decimal(str(cart_item["price"])).quantize(
            Decimal("0.01")
        )
        discount_value = Decimal(str(offer["discount_value"]))

        if unit_price <= 0 or discount_value <= 0:
            continue

        if offer["discount_type"] == "percentage":
            per_unit_discount = (
                unit_price * discount_value / Decimal("100")
            ).quantize(Decimal("0.01"))
        else:
            per_unit_discount = discount_value.quantize(Decimal("0.01"))

        per_unit_discount = min(
            max(Decimal("0.00"), per_unit_discount),
            unit_price
        ).quantize(Decimal("0.01"))

        if per_unit_discount <= 0:
            continue

        candidate = {
            "offer_id": int(offer["offer_id"]),
            "title": offer["title"],
            "discount_type": offer["discount_type"],
            "discount_value": discount_value,
            "product_id": product_id,
            "product_name": offer["product_name"],
            "unit_label": offer["unit_label"],
            "image_url": offer["image_url"],
            "quantity": eligible_quantity,
            "unit_price": unit_price,
            "discount_per_unit": per_unit_discount,
            "discount_amount": (
                per_unit_discount * eligible_quantity
            ).quantize(Decimal("0.01"))
        }

        previous = best_by_product.get(product_id)

        if (
            previous is None
            or candidate["discount_per_unit"] > previous["discount_per_unit"]
            or (
                candidate["discount_per_unit"] == previous["discount_per_unit"]
                and candidate["offer_id"] < previous["offer_id"]
            )
        ):
            best_by_product[product_id] = candidate

    applications_by_offer = {}

    for selected in best_by_product.values():
        offer_id = selected["offer_id"]

        application = applications_by_offer.setdefault(
            offer_id,
            {
                "offer_id": offer_id,
                "title": selected["title"],
                "discount_type": selected["discount_type"],
                "discount_value": selected["discount_value"],
                "eligible_subtotal": Decimal("0.00"),
                "discount_amount": Decimal("0.00"),
                "items": []
            }
        )

        application["eligible_subtotal"] += (
            selected["unit_price"] * selected["quantity"]
        )
        application["discount_amount"] += selected["discount_amount"]
        application["items"].append(selected)

    applications = sorted(
        applications_by_offer.values(),
        key=lambda application: application["offer_id"]
    )

    total_savings = Decimal("0.00")

    for application in applications:
        application["eligible_subtotal"] = (
            application["eligible_subtotal"].quantize(Decimal("0.01"))
        )
        application["discount_amount"] = (
            application["discount_amount"].quantize(Decimal("0.01"))
        )
        total_savings += application["discount_amount"]

    return applications, total_savings.quantize(Decimal("0.01"))



def _attach_special_offer_badges(products):
    """
    Attach the same best applicable active special offer
    selected by the existing checkout discount calculator.
    Read-only: no cart, order, stock or database writes.
    """
    products = list(products or [])
    unique_items = {}

    for product in products:
        product_id = int(product["id"])
        unique_items[product_id] = {
            "product_id": product_id,
            "quantity": 1,
            "price": product["price"]
        }
        product["special_offer_badge"] = None

    if not unique_items:
        return products

    offers = query_all(
        """
        SELECT
            o.id AS offer_id,
            o.title,
            o.discount_type,
            o.discount_value,
            oi.product_id,
            p.name AS product_name,
            p.price AS unit_price,
            p.unit_label,
            p.image_url
        FROM offers o
        JOIN offer_items oi ON oi.offer_id = o.id
        JOIN products p ON p.id = oi.product_id
        WHERE o.offer_type = 'special'
          AND o.is_active = 1
          AND o.archived_at IS NULL
          AND (o.starts_at IS NULL OR o.starts_at <= NOW())
          AND (o.ends_at IS NULL OR o.ends_at >= NOW())
          AND p.is_active = 1
        ORDER BY o.id ASC, p.id ASC
        """
    )

    applications, _ = _calculate_special_discount_summary(
        list(unique_items.values()), offers
    )

    selected = {
        int(item["product_id"]): item
        for application in applications
        for item in application["items"]
    }

    def clean_amount(value):
        return format(
            Decimal(str(value)).quantize(Decimal("0.01")), "f"
        ).rstrip("0").rstrip(".")

    for product in products:
        item = selected.get(int(product["id"]))
        if not item:
            continue

        if item["discount_type"] == "percentage":
            label = clean_amount(item["discount_value"]) + "% OFF"
        else:
            label = "?" + clean_amount(item["discount_per_unit"]) + " OFF"

        product["special_offer_badge"] = {
            "label": label,
            "title": item["title"]
        }

    return products



def _attach_special_offer_badges(products):
    """
    Attach the same best applicable active special offer
    selected by the existing checkout discount calculator.
    Read-only: no cart, order, stock or database writes.
    """
    products = list(products or [])
    unique_items = {}

    for product in products:
        product_id = int(product["id"])
        unique_items[product_id] = {
            "product_id": product_id,
            "quantity": 1,
            "price": product["price"]
        }
        product["special_offer_badge"] = None

    if not unique_items:
        return products

    offers = query_all(
        """
        SELECT
            o.id AS offer_id,
            o.title,
            o.discount_type,
            o.discount_value,
            oi.product_id,
            p.name AS product_name,
            p.price AS unit_price,
            p.unit_label,
            p.image_url
        FROM offers o
        JOIN offer_items oi ON oi.offer_id = o.id
        JOIN products p ON p.id = oi.product_id
        WHERE o.offer_type = 'special'
          AND o.is_active = 1
          AND o.archived_at IS NULL
          AND (o.starts_at IS NULL OR o.starts_at <= NOW())
          AND (o.ends_at IS NULL OR o.ends_at >= NOW())
          AND p.is_active = 1
        ORDER BY o.id ASC, p.id ASC
        """
    )

    applications, _ = _calculate_special_discount_summary(
        list(unique_items.values()), offers
    )

    selected = {
        int(item["product_id"]): item
        for application in applications
        for item in application["items"]
    }

    def clean_amount(value):
        return format(
            Decimal(str(value)).quantize(Decimal("0.01")), "f"
        ).rstrip("0").rstrip(".")

    for product in products:
        item = selected.get(int(product["id"]))
        if not item:
            continue

        if item["discount_type"] == "percentage":
            label = clean_amount(item["discount_value"]) + "% OFF"
        else:
            label = "?" + clean_amount(item["discount_per_unit"]) + " OFF"

        product["special_offer_badge"] = {
            "label": label,
            "title": item["title"]
        }

    return products


def _get_cart_special_discount_summary(items, reserved_qty=None):
    """Fetch active special offers and calculate the cart discount."""
    offers = query_all(
        """
        SELECT
            o.id AS offer_id,
            o.title,
            o.discount_type,
            o.discount_value,
            oi.product_id,
            p.name AS product_name,
            p.price AS unit_price,
            p.unit_label,
            p.image_url
        FROM offers o
        JOIN offer_items oi ON oi.offer_id = o.id
        JOIN products p ON p.id = oi.product_id
        WHERE o.offer_type = 'special'
          AND o.is_active = 1
          AND o.archived_at IS NULL
          AND (o.starts_at IS NULL OR o.starts_at <= NOW())
          AND (o.ends_at IS NULL OR o.ends_at >= NOW())
          AND p.is_active = 1
        ORDER BY o.id ASC, p.id ASC
        """
    )

    return _calculate_special_discount_summary(
        items, offers, reserved_qty
    )


def _get_cart_combo_reserved_quantities(cart_id):
    """Return product quantities already reserved by active cart combos."""
    rows = query_all(
        """
        SELECT aci.product_id, SUM(aci.quantity) AS quantity
        FROM cart_combo_applications cca
        JOIN cart_combo_application_items aci ON aci.application_id = cca.id
        JOIN offers o ON o.id = cca.offer_id
        WHERE cca.cart_id = %s
          AND o.offer_type = 'combo'
          AND o.is_active = 1
          AND o.archived_at IS NULL
          AND (o.starts_at IS NULL OR o.starts_at <= NOW())
          AND (o.ends_at IS NULL OR o.ends_at >= NOW())
        GROUP BY aci.product_id
        """,
        (cart_id,)
    )
    return {
        int(row["product_id"]): int(row["quantity"])
        for row in rows
    }


# ============================================================
# SMART COUPON HELPERS
# ============================================================

def _india_now():
    """Return current India time with timezone information."""
    return datetime.now(ZoneInfo("Asia/Kolkata"))


def _has_qualifying_purchase(user_id):
    """
    First purchase eligibility:
    - Razorpay: payment must be paid.
    - COD: payment must be paid and order delivered.
    - Cancelled/failed/pending COD orders do not qualify.
    """
    purchase = query_one(
        """
        SELECT id
        FROM orders
        WHERE user_id = %s
          AND payment_status = 'paid'
          AND (
                payment_method = 'razorpay'
                OR (
                    payment_method = 'cod'
                    AND status = 'delivered'
                )
          )
        LIMIT 1
        """,
        (user_id,)
    )
    return bool(purchase)


def _calculate_coupon_discount(coupon, subtotal, combo_discount=0):
    """Calculate coupon savings after existing combo discounts."""
    subtotal = Decimal(str(subtotal)).quantize(Decimal("0.01"))
    combo_discount = Decimal(str(combo_discount)).quantize(Decimal("0.01"))

    remaining = max(
        Decimal("0.00"),
        subtotal - combo_discount
    )

    if remaining <= 0:
        return Decimal("0.00")

    value = Decimal(str(coupon["discount_value"]))

    if coupon["discount_type"] == "percentage":
        discount = remaining * value / Decimal("100")
    else:
        discount = value

    if coupon.get("max_discount") is not None:
        discount = min(
            discount,
            Decimal(str(coupon["max_discount"]))
        )

    return min(discount, remaining).quantize(Decimal("0.01"))


def _coupon_campaign_eligible(coupon, user_id, subtotal, now=None):
    """Check whether an automatic campaign coupon is eligible."""
    now = now or _india_now()
    now_naive = now.replace(tzinfo=None)

    if not coupon["is_active"]:
        return False

    if not coupon["auto_apply"]:
        return False

    if coupon["campaign_type"] == "general":
        return False

    if (
        coupon["usage_limit"] is not None
        and int(coupon["used_count"]) >= int(coupon["usage_limit"])
    ):
        return False

    starts_at = coupon.get("starts_at")
    ends_at = coupon.get("ends_at")

    if starts_at and starts_at > now_naive:
        return False

    if ends_at and ends_at < now_naive:
        return False

    subtotal = Decimal(str(subtotal))

    if subtotal < Decimal(str(coupon["min_order_amount"])):
        return False

    campaign_type = coupon["campaign_type"]

    if campaign_type == "first_purchase":
        if _has_qualifying_purchase(user_id):
            return False

    elif campaign_type == "cart_slab":
        # Minimum cart amount is controlled by admin.
        pass

    elif campaign_type == "wednesday":
        if now.weekday() != 2:
            return False

    else:
        return False

    return True


def _get_best_auto_coupon(user_id, subtotal, combo_discount=0):
    """
    Return the eligible automatic coupon with the highest discount.
    Only one coupon is selected; combo savings remain separate.
    """
    now = _india_now()

    coupons = query_all(
        """
        SELECT *
        FROM coupons
        WHERE is_active = 1
          AND auto_apply = 1
          AND campaign_type <> 'general'
          AND (starts_at IS NULL OR starts_at <= %s)
          AND (ends_at IS NULL OR ends_at >= %s)
          AND (usage_limit IS NULL OR used_count < usage_limit)
        ORDER BY min_order_amount DESC, id DESC
        """,
        (
            now.replace(tzinfo=None),
            now.replace(tzinfo=None)
        )
    )

    best_coupon = None
    best_discount = Decimal("0.00")

    for coupon in coupons:
        if not _coupon_campaign_eligible(
            coupon, user_id, subtotal, now
        ):
            continue

        discount = _calculate_coupon_discount(
            coupon, subtotal, combo_discount
        )

        if discount > best_discount:
            best_coupon = coupon
            best_discount = discount

    if not best_coupon:
        return None

    return {
        "coupon": best_coupon,
        "discount": best_discount
    }

def _get_cart_combo_summary(cart_id):
    """Return active cart combo applications and their live selling-price savings."""
    applications = query_all(
        """SELECT cca.id, cca.offer_id, o.title, o.discount_type,
                  o.discount_value, o.image_url
           FROM cart_combo_applications cca
           JOIN offers o ON o.id=cca.offer_id
           WHERE cca.cart_id=%s AND o.is_active=1
             AND o.archived_at IS NULL
             AND o.offer_type='combo'
             AND (o.starts_at IS NULL OR o.starts_at<=NOW())
             AND (o.ends_at IS NULL OR o.ends_at>=NOW())
           ORDER BY cca.created_at DESC, cca.id DESC""",
        (cart_id,)
    )
    total_savings = Decimal("0.00")
    for application in applications:
        products = query_all(
            """SELECT aci.product_id, aci.quantity, p.name, p.price, p.unit_label,
                      p.image_url
               FROM cart_combo_application_items aci
               JOIN products p ON p.id=aci.product_id
               WHERE aci.application_id=%s AND p.is_active=1
               ORDER BY p.name""",
            (application["id"],)
        )
        application["items"] = products
        application["combo_subtotal"] = sum(
            (Decimal(str(x["price"])) * int(x["quantity"]) for x in products),
            Decimal("0.00")
        ).quantize(Decimal("0.01"))
        application["discount_amount"] = _combo_discount_amount(
            application["combo_subtotal"],
            application["discount_type"],
            application["discount_value"]
        )
        total_savings += application["discount_amount"]
    return applications, total_savings.quantize(Decimal("0.01"))


# ============================================================
# CART PAGE
# ============================================================

@app.get("/cart")
@login_required
def cart():

    cart_id = get_or_create_cart(
        g.user["id"]
    )

    items = query_all(
        """
        SELECT
            ci.id,
            ci.quantity,
            p.id AS product_id,
            p.name,
            p.slug,
            p.price,
            p.unit_label,
            p.image_url,
            (ci.quantity * p.price) AS line_total,
            p.stock_quantity
        FROM cart_items ci
        JOIN products p ON p.id=ci.product_id
        WHERE ci.cart_id=%s
        ORDER BY ci.added_at DESC
        """,
        (cart_id,)
    )

    subtotal = sum(
        (
            Decimal(str(item["line_total"]))
            for item in items
        ),
        Decimal("0.00")
    )

    combo_applications, combo_savings = _get_cart_combo_summary(cart_id)

    # Exclude quantities already reserved by combo offers.
    combo_reserved_qty = {}
    for application in combo_applications:
        for combo_item in application.get("items", []):
            product_id = int(combo_item["product_id"])
            combo_reserved_qty[product_id] = (
                combo_reserved_qty.get(product_id, 0)
                + int(combo_item["quantity"])
            )

    special_applications, special_savings = (
        _get_cart_special_discount_summary(items, combo_reserved_qty)
    )

    total_offer_savings = combo_savings + special_savings

    return render_template(
        "user/cart.html",
        items=items,
        subtotal=subtotal,
        combo_applications=combo_applications,
        combo_savings=combo_savings,
        special_applications=special_applications,
        special_savings=special_savings,
        payable_subtotal=max(
            Decimal("0.00"),
            subtotal - total_offer_savings
        )
    )


# ============================================================
# ADD TO CART
# ============================================================

@app.post("/cart/add/<int:product_id>")
@login_required
def add_to_cart(product_id):

    product = query_one(
        """
        SELECT id, stock_quantity, is_active
        FROM products
        WHERE id=%s
        """,
        (product_id,)
    )

    if not product or not product["is_active"]:
        abort(404)

    if product["stock_quantity"] < 1:
        flash(
            "This product is currently out of stock.",
            "warning"
        )

        return redirect(
            request.referrer or url_for("products")
        )

    cart_id = get_or_create_cart(
        g.user["id"]
    )

    row = query_one(
        """
        SELECT id, quantity
        FROM cart_items
        WHERE cart_id=%s AND product_id=%s
        """,
        (cart_id, product_id)
    )

    if row:

        if (
            row["quantity"] + 1
            > product["stock_quantity"]
        ):
            flash(
                "You have reached the available stock limit.",
                "warning"
            )

        else:
            execute(
                """
                UPDATE cart_items
                SET quantity=quantity+1
                WHERE id=%s
                """,
                (row["id"],)
            )

            flash(
                "Product quantity updated in cart.",
                "success"
            )

    else:
        execute(
            """
            INSERT INTO cart_items
                (cart_id, product_id, quantity)
            VALUES (%s, %s, 1)
            """,
            (cart_id, product_id)
        )

        flash(
            "Product added to your cart.",
            "success"
        )

    return redirect(
        request.referrer or url_for("cart")
    )


# ============================================================
# UPDATE CART
# ============================================================

@app.post("/cart/update/<int:item_id>")
@login_required
def update_cart(item_id):

    try:
        quantity = int(
            request.form.get("quantity", "1")
        )

    except ValueError:
        quantity = 1

    row = query_one(
        """
        SELECT
            ci.id,
            p.stock_quantity
        FROM cart_items ci
        JOIN carts c ON c.id=ci.cart_id
        JOIN products p ON p.id=ci.product_id
        WHERE ci.id=%s AND c.user_id=%s
        """,
        (item_id, g.user["id"])
    )

    if not row:
        abort(404)

    if quantity <= 0:
        cart_id = query_one(
            "SELECT cart_id FROM cart_items WHERE id=%s", (item_id,)
        )["cart_id"]
        execute("DELETE FROM cart_combo_applications WHERE cart_id=%s", (cart_id,))
        execute(
            "DELETE FROM cart_items WHERE id=%s",
            (item_id,)
        )

    elif quantity <= row["stock_quantity"]:
        cart_id = query_one(
            "SELECT cart_id FROM cart_items WHERE id=%s", (item_id,)
        )["cart_id"]
        execute("DELETE FROM cart_combo_applications WHERE cart_id=%s", (cart_id,))
        execute(
            """
            UPDATE cart_items
            SET quantity=%s
            WHERE id=%s
            """,
            (quantity, item_id)
        )

    else:
        flash(
            "Requested quantity exceeds available stock.",
            "warning"
        )

    return redirect(
        url_for("cart")
    )


# ============================================================
# REMOVE CART ITEM
# ============================================================

@app.post("/cart/remove/<int:item_id>")
@login_required
def remove_cart_item(item_id):

    owned_item = query_one(
        """SELECT ci.cart_id FROM cart_items ci JOIN carts c ON c.id=ci.cart_id
           WHERE ci.id=%s AND c.user_id=%s""",
        (item_id, g.user["id"])
    )
    if owned_item:
        execute("DELETE FROM cart_combo_applications WHERE cart_id=%s", (owned_item["cart_id"],))
        execute(
            """
            DELETE ci
            FROM cart_items ci
            JOIN carts c ON c.id=ci.cart_id
            WHERE ci.id=%s AND c.user_id=%s
            """,
            (item_id, g.user["id"])
        )

    flash(
        "Item removed from cart.",
        "success"
    )

    return redirect(
        url_for("cart")
    )


# ============================================================
# ADD A COMPLETE COMBO TO THE EXISTING CUSTOMER CART
# ============================================================

@app.post("/offers/<int:offer_id>/add-to-cart")
@login_required
def add_combo_to_cart(offer_id):
    if g.user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))

    offer = query_one(
        """SELECT id,title,discount_type,discount_value FROM offers
           WHERE id=%s AND offer_type='combo' AND is_active=1
             AND archived_at IS NULL
             AND (starts_at IS NULL OR starts_at<=NOW())
             AND (ends_at IS NULL OR ends_at>=NOW())""",
        (offer_id,)
    )
    if not offer:
        flash("This combo offer is no longer available.", "warning")
        return redirect(url_for("customer_offers"))

    combo_items = query_all(
        """SELECT oi.product_id,oi.quantity,p.name,p.stock_quantity,p.is_active
           FROM offer_items oi JOIN products p ON p.id=oi.product_id
           WHERE oi.offer_id=%s ORDER BY p.name""",
        (offer_id,)
    )
    if len(combo_items) < 2 or any(not x["is_active"] for x in combo_items):
        flash("This combo is temporarily unavailable.", "warning")
        return redirect(url_for("customer_offers"))

    cart_id = get_or_create_cart(g.user["id"])
    db = get_db()
    try:
        with db.cursor() as cur:
            # Lock and validate all products before changing the cart.
            for item in combo_items:
                cur.execute(
                    "SELECT id,stock_quantity,is_active FROM products WHERE id=%s FOR UPDATE",
                    (item["product_id"],)
                )
                product = cur.fetchone()
                cur.execute(
                    "SELECT quantity FROM cart_items WHERE cart_id=%s AND product_id=%s FOR UPDATE",
                    (cart_id, item["product_id"])
                )
                existing = cur.fetchone()
                existing_qty = int(existing["quantity"]) if existing else 0
                if (not product or not product["is_active"]
                        or existing_qty + int(item["quantity"]) > int(product["stock_quantity"])):
                    raise ValueError(f"Not enough stock for {item['name']} to add this combo.")

            cur.execute(
                "INSERT INTO cart_combo_applications (cart_id,offer_id) VALUES (%s,%s)",
                (cart_id, offer_id)
            )
            application_id = cur.lastrowid
            for item in combo_items:
                cur.execute(
                    """INSERT INTO cart_combo_application_items
                       (application_id,product_id,quantity) VALUES (%s,%s,%s)""",
                    (application_id, item["product_id"], item["quantity"])
                )
                cur.execute(
                    "SELECT id FROM cart_items WHERE cart_id=%s AND product_id=%s FOR UPDATE",
                    (cart_id, item["product_id"])
                )
                cart_row = cur.fetchone()
                if cart_row:
                    cur.execute(
                        "UPDATE cart_items SET quantity=quantity+%s WHERE id=%s",
                        (item["quantity"], cart_row["id"])
                    )
                else:
                    cur.execute(
                        "INSERT INTO cart_items (cart_id,product_id,quantity) VALUES (%s,%s,%s)",
                        (cart_id, item["product_id"], item["quantity"])
                    )
        db.commit()
        flash(f"{offer['title']} added to your cart with combo savings.", "success")
        return redirect(url_for("cart"))
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("customer_offers"))
    except Exception:
        db.rollback()
        current_app.logger.exception("Could not add combo offer %s to cart", offer_id)
        flash("We could not add this combo. Please try again.", "danger")
        return redirect(url_for("customer_offers"))


# ============================================================
# INDIA PINCODE LOOKUP API
# ============================================================

@app.get("/api/pincode/<pin>")
@login_required
def lookup_indian_pincode(pin):
    """Return the Post Office choices associated with an Indian PIN code."""
    pin = str(pin).strip()

    if not re.fullmatch(r"[1-9][0-9]{5}", pin):
        return jsonify({
            "success": False,
            "message": "Enter a valid 6-digit Indian PIN code."
        }), 400

    api_request = Request(
        f"https://api.postalpincode.in/pincode/{pin}",
        headers={
            "User-Agent": "KIYARA-Dairy/1.0",
            "Accept": "application/json"
        }
    )

    try:
        with urlopen(api_request, timeout=12) as response:
            payload = json.loads(response.read().decode("utf-8"))

        if (
            not isinstance(payload, list)
            or not payload
            or not isinstance(payload[0], dict)
            or payload[0].get("Status") != "Success"
            or not isinstance(payload[0].get("PostOffice"), list)
        ):
            return jsonify({
                "success": False,
                "message": "No Post Offices found for this PIN code."
            }), 404

        offices = []
        seen = set()
        for office in payload[0]["PostOffice"]:
            if not isinstance(office, dict):
                continue

            name = str(office.get("Name") or "").strip()
            district = str(office.get("District") or "").strip()
            state = str(office.get("State") or "").strip()
            if not name or not district or not state:
                continue

            key = (name.casefold(), district.casefold(), state.casefold())
            if key in seen:
                continue
            seen.add(key)

            offices.append({
                "name": name,
                "district": district,
                "state": state,
                "branch_type": str(office.get("BranchType") or ""),
                "delivery_status": str(office.get("DeliveryStatus") or ""),
                "division": str(office.get("Division") or ""),
                "region": str(office.get("Region") or ""),
                "circle": str(office.get("Circle") or "")
            })

        if not offices:
            return jsonify({
                "success": False,
                "message": "No usable Post Office details found for this PIN code."
            }), 404

        # A PIN code should resolve to one state/district grouping. Avoid
        # silently returning a mixed-state list if the upstream data is odd.
        states = {office["state"] for office in offices}
        districts = {office["district"] for office in offices}
        if len(states) != 1 or len(districts) != 1:
            current_app.logger.warning(
                "PIN lookup returned multiple state/district values for %s", pin
            )

        return jsonify({
            "success": True,
            "pincode": pin,
            "country": "India",
            "state": offices[0]["state"],
            "district": offices[0]["district"],
            "offices": offices
        })

    except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as error:
        current_app.logger.warning("PIN lookup failed for %s: %s", pin, error)
        return jsonify({
            "success": False,
            "message": "PIN lookup service is temporarily unavailable. Please try again."
        }), 502
    except Exception:
        current_app.logger.exception("Unexpected PIN lookup error for %s", pin)
        return jsonify({
            "success": False,
            "message": "Unable to look up this PIN right now."
        }), 500


# ============================================================
# CHECKOUT AND ORDER PLACEMENT
# ============================================================

@app.route("/checkout", methods=["GET", "POST"])
@login_required
def checkout():
    if g.user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))

    cart_id = get_or_create_cart(g.user["id"])

    items = query_all(
        """
        SELECT ci.product_id, ci.quantity, p.name, p.sku, p.price,
               p.unit_label, p.image_url, p.stock_quantity, p.is_active
        FROM cart_items ci
        JOIN products p ON p.id=ci.product_id
        WHERE ci.cart_id=%s
        ORDER BY ci.added_at
        """,
        (cart_id,)
    )

    if not items:
        flash("Your cart is empty. Add products before checkout.", "warning")
        return redirect(url_for("cart"))

    subtotal = sum(
        (Decimal(str(x["price"])) * int(x["quantity"]) for x in items),
        Decimal("0.00")
    )

    combo_applications, combo_discount = _get_cart_combo_summary(cart_id)
    reserved_qty = _get_cart_combo_reserved_quantities(cart_id)
    special_applications, special_savings = _get_cart_special_discount_summary(items, reserved_qty)

    saved_addresses = query_all(
        "SELECT * FROM addresses WHERE user_id=%s ORDER BY is_default DESC, id DESC",
        (g.user["id"],)
    )

    if request.method == "POST":
        recipient_name = request.form.get("recipient_name", "").strip()
        phone = request.form.get("phone", "").strip()
        line1 = request.form.get("address_line1", "").strip()
        line2 = request.form.get("address_line2", "").strip()
        landmark = request.form.get("landmark", "").strip()
        city = request.form.get("city", "").strip()
        state = request.form.get("state", "").strip()
        postal_code = request.form.get("postal_code", "").strip()
        country = request.form.get("country", "India").strip() or "India"
        customer_note = request.form.get("customer_note", "").strip()
        payment_method = request.form.get("payment_method", "cod").strip()
        coupon_code = request.form.get("coupon_code", "").strip().upper()

        if not all([recipient_name, phone, line1, city, state, postal_code]):
            flash("Please complete all required delivery address fields.", "danger")
            return render_template(
                "user/checkout.html",
                items=items,
                subtotal=subtotal,
                addresses=saved_addresses,
                combo_savings=combo_discount if request.method == "POST" else Decimal("0.00"),
                combo_applications=combo_applications,
                special_applications=special_applications,
                special_savings=special_savings,
                payable_subtotal=max(Decimal("0.00"), subtotal - (combo_discount if request.method == "POST" else Decimal("0.00")) - (special_savings if request.method == "POST" else Decimal("0.00")))
            )

        if not phone.isdigit() or not (10 <= len(phone) <= 15):
            flash("Enter a valid contact phone number.", "danger")
            return render_template(
                "user/checkout.html",
                items=items,
                subtotal=subtotal,
                addresses=saved_addresses,
                combo_savings=combo_discount if request.method == "POST" else Decimal("0.00"),
                combo_applications=combo_applications,
                special_applications=special_applications,
                special_savings=special_savings,
                payable_subtotal=max(Decimal("0.00"), subtotal - (combo_discount if request.method == "POST" else Decimal("0.00")) - (special_savings if request.method == "POST" else Decimal("0.00")))
            )

        if payment_method not in {"cod", "razorpay"}:
            flash("Selected payment method is not available.", "warning")
            return render_template(
                "user/checkout.html",
                items=items,
                subtotal=subtotal,
                addresses=saved_addresses,
                combo_savings=combo_discount if request.method == "POST" else Decimal("0.00"),
                combo_applications=combo_applications,
                special_applications=special_applications,
                special_savings=special_savings,
                payable_subtotal=max(Decimal("0.00"), subtotal - (combo_discount if request.method == "POST" else Decimal("0.00")) - (special_savings if request.method == "POST" else Decimal("0.00")))
            )

        # Check delivery serviceability.
        delivery = query_one(
            """
            SELECT delivery_charge, minimum_order_amount
            FROM delivery_locations
            WHERE postal_code=%s AND is_serviceable=1
            LIMIT 1
            """,
            (postal_code,)
        )

        configured_areas = query_one(
            "SELECT COUNT(*) AS n FROM delivery_locations WHERE is_serviceable=1"
        )

        if configured_areas and configured_areas["n"] and not delivery:
            flash(
                "Sorry, delivery is not currently available for this postal code.",
                "danger"
            )
            return render_template(
                "user/checkout.html",
                items=items,
                subtotal=subtotal,
                addresses=saved_addresses,
                combo_savings=combo_discount if request.method == "POST" else Decimal("0.00"),
                combo_applications=combo_applications,
                special_applications=special_applications,
                special_savings=special_savings,
                payable_subtotal=max(Decimal("0.00"), subtotal - (combo_discount if request.method == "POST" else Decimal("0.00")) - (special_savings if request.method == "POST" else Decimal("0.00")))
            )

        delivery_charge = (
            Decimal(str(delivery["delivery_charge"]))
            if delivery else Decimal("0.00")
        )

        if delivery and subtotal < Decimal(str(delivery["minimum_order_amount"])):
            flash(
                "Your order does not meet the minimum order amount for this delivery area.",
                "warning"
            )
            return render_template(
                "user/checkout.html",
                items=items,
                subtotal=subtotal,
                addresses=saved_addresses,
                combo_savings=combo_discount if request.method == "POST" else Decimal("0.00"),
                combo_applications=combo_applications,
                special_applications=special_applications,
                special_savings=special_savings,
                payable_subtotal=max(Decimal("0.00"), subtotal - (combo_discount if request.method == "POST" else Decimal("0.00")) - (special_savings if request.method == "POST" else Decimal("0.00")))
            )

        # Validate active combo applications from this cart.
        combo_applications, combo_discount = _get_cart_combo_summary(cart_id)
        reserved_qty = _get_cart_combo_reserved_quantities(cart_id)
        special_applications, special_savings = _get_cart_special_discount_summary(items, reserved_qty)

        # Validate coupon. Coupon minimum remains based on original cart subtotal;
        # its discount is calculated after combo savings to avoid double-counting.
        coupon_discount = Decimal("0.00")
        discount = Decimal("0.00")
        coupon_id = None

        if coupon_code:
            coupon = query_one(
                """
                SELECT * FROM coupons
                WHERE code=%s AND is_active=1
                AND (starts_at IS NULL OR starts_at<=NOW())
                AND (ends_at IS NULL OR ends_at>=NOW())
                AND (usage_limit IS NULL OR used_count<usage_limit)
                """,
                (coupon_code,)
            )

            if not coupon:
                flash(
                    "This coupon is invalid, expired or no longer available.",
                    "danger"
                )
                return render_template(
                    "user/checkout.html",
                    items=items,
                    subtotal=subtotal,
                    addresses=saved_addresses,
                    combo_savings=combo_discount,
                    combo_applications=combo_applications,
                    special_applications=special_applications,
                    special_savings=special_savings,
                    payable_subtotal=max(Decimal("0.00"), subtotal - combo_discount - special_savings)
                )

            if subtotal < Decimal(str(coupon["min_order_amount"])):
                flash(
                    "Your cart does not meet this coupon's minimum order amount.",
                    "warning"
                )
                return render_template(
                    "user/checkout.html",
                    items=items,
                    subtotal=subtotal,
                    addresses=saved_addresses,
                    combo_savings=combo_discount,
                    combo_applications=combo_applications,
                    special_applications=special_applications,
                    special_savings=special_savings,
                    payable_subtotal=max(Decimal("0.00"), subtotal - combo_discount - special_savings)
                )

            remaining_after_combo = max(Decimal("0.00"), subtotal - combo_discount - special_savings)
            if coupon["discount_type"] == "percentage":
                coupon_discount = (
                    remaining_after_combo
                    * Decimal(str(coupon["discount_value"]))
                    / Decimal("100")
                )
            else:
                coupon_discount = Decimal(str(coupon["discount_value"]))

            if coupon["max_discount"] is not None:
                coupon_discount = min(
                    coupon_discount,
                    Decimal(str(coupon["max_discount"]))
                )

            coupon_discount = min(coupon_discount, remaining_after_combo).quantize(Decimal("0.01"))
            coupon_id = coupon["id"]

        discount = min(subtotal, combo_discount + special_savings + coupon_discount).quantize(Decimal("0.01"))
        total = max(
            Decimal("0.00"),
            subtotal + delivery_charge - discount
        ).quantize(Decimal("0.01"))

        if payment_method == "razorpay":
            if not RAZORPAY_KEY_ID or not RAZORPAY_KEY_SECRET:
                flash(
                    "Online payment is not configured. Please choose Cash on Delivery.",
                    "danger"
                )
                return redirect(url_for("checkout"))

            if total <= Decimal("0.00"):
                flash(
                    "Online payment requires an amount greater than zero. Please choose Cash on Delivery.",
                    "warning"
                )
                return redirect(url_for("checkout"))

        db = get_db()

        try:
            with db.cursor() as cur:

                # Lock and validate coupon.
                if coupon_id:
                    cur.execute(
                        """
                        SELECT id,usage_limit,used_count
                        FROM coupons
                        WHERE id=%s AND is_active=1
                        AND (starts_at IS NULL OR starts_at<=NOW())
                        AND (ends_at IS NULL OR ends_at>=NOW())
                        FOR UPDATE
                        """,
                        (coupon_id,)
                    )

                    locked_coupon = cur.fetchone()

                    if (
                        not locked_coupon
                        or (
                            locked_coupon["usage_limit"] is not None
                            and locked_coupon["used_count"] >= locked_coupon["usage_limit"]
                        )
                    ):
                        raise ValueError(
                            "This coupon has just expired or reached its usage limit. "
                            "Please remove it and try again."
                        )

                # Lock cart products and validate current stock and prices.
                cur.execute(
                    """
                    SELECT ci.product_id, ci.quantity, p.name, p.sku, p.price,
                           p.unit_label, p.image_url, p.stock_quantity, p.is_active
                    FROM cart_items ci
                    JOIN products p ON p.id=ci.product_id
                    WHERE ci.cart_id=%s
                    FOR UPDATE
                    """,
                    (cart_id,)
                )

                locked_items = cur.fetchall()

                if not locked_items:
                    raise ValueError("Your cart is empty.")

                current_subtotal = Decimal("0.00")

                for item in locked_items:
                    if not item["is_active"] or item["quantity"] > item["stock_quantity"]:
                        raise ValueError(
                            f"Insufficient stock for {item['name']}. Please update your cart."
                        )

                    current_subtotal += (
                        Decimal(str(item["price"])) * int(item["quantity"])
                    )

                if current_subtotal != subtotal:
                    raise ValueError(
                        "Product prices changed. Please review your cart and try again."
                    )

                # Lock active combo applications and their required product quantities.
                cur.execute(
                    """SELECT cca.id,cca.offer_id,o.title,o.discount_type,o.discount_value
                       FROM cart_combo_applications cca
                       JOIN offers o ON o.id=cca.offer_id
                       WHERE cca.cart_id=%s AND o.is_active=1 AND o.archived_at IS NULL AND o.offer_type='combo'
                         AND (o.starts_at IS NULL OR o.starts_at<=NOW())
                         AND (o.ends_at IS NULL OR o.ends_at>=NOW())
                       FOR UPDATE""",
                    (cart_id,)
                )
                locked_combos = cur.fetchall()
                cart_qty = {int(x["product_id"]): int(x["quantity"]) for x in locked_items}
                reserved_qty = {}
                verified_combos = []
                for combo in locked_combos:
                    cur.execute(
                        """SELECT aci.product_id,aci.quantity,p.name,p.price,p.unit_label,p.image_url
                           FROM cart_combo_application_items aci
                           JOIN products p ON p.id=aci.product_id
                           WHERE aci.application_id=%s FOR UPDATE""",
                        (combo["id"],)
                    )
                    combo_products = cur.fetchall()
                    if len(combo_products) < 2:
                        raise ValueError("A combo in your cart is incomplete. Please add it again.")
                    combo_subtotal = Decimal("0.00")
                    for cp in combo_products:
                        pid = int(cp["product_id"])
                        reserved_qty[pid] = reserved_qty.get(pid, 0) + int(cp["quantity"])
                        combo_subtotal += Decimal(str(cp["price"])) * int(cp["quantity"])
                    verified_combos.append((combo, combo_products, combo_subtotal.quantize(Decimal("0.01"))))
                for pid, reserved in reserved_qty.items():
                    if reserved > cart_qty.get(pid, 0):
                        raise ValueError("Your cart quantities changed after applying a combo. Please add the combo again.")
                locked_combo_discount = sum(
                    (_combo_discount_amount(sub, c["discount_type"], c["discount_value"])
                     for c, _products, sub in verified_combos),
                    Decimal("0.00")
                ).quantize(Decimal("0.01"))
                if locked_combo_discount != combo_discount:
                    raise ValueError("Combo offer prices changed. Please review your cart and try again.")

                # Lock active special offers before calculating the final order amount.
                cur.execute(
                    """
                    SELECT
                        o.id AS offer_id,
                        o.title,
                        o.discount_type,
                        o.discount_value,
                        oi.product_id,
                        p.name AS product_name,
                        p.unit_label,
                        p.image_url
                    FROM offers o
                    JOIN offer_items oi ON oi.offer_id = o.id
                    JOIN products p ON p.id = oi.product_id
                    WHERE o.offer_type = 'special'
                      AND o.is_active = 1
                      AND o.archived_at IS NULL
                      AND (o.starts_at IS NULL OR o.starts_at <= NOW())
                      AND (o.ends_at IS NULL OR o.ends_at >= NOW())
                      AND p.is_active = 1
                    ORDER BY o.id ASC, p.id ASC
                    FOR UPDATE
                    """
                )
                locked_special_offers = cur.fetchall()

                locked_special_applications, locked_special_savings = (
                    _calculate_special_discount_summary(
                        locked_items,
                        locked_special_offers,
                        reserved_qty
                    )
                )

                if locked_special_savings != special_savings:
                    raise ValueError(
                        "Special offers or eligible quantities changed. "
                        "Please review your cart and try again."
                    )

                special_applications = locked_special_applications
                special_savings = locked_special_savings

                locked_coupon_discount = min(
                    coupon_discount, max(Decimal("0.00"), current_subtotal - locked_combo_discount - locked_special_savings)
                ).quantize(Decimal("0.01"))
                discount = min(current_subtotal, locked_combo_discount + locked_special_savings + locked_coupon_discount).quantize(Decimal("0.01"))
                total = max(Decimal("0.00"), current_subtotal + delivery_charge - discount).quantize(Decimal("0.01"))

                order_number = (
                    "KYR-"
                    + datetime.now().strftime("%y%m%d")
                    + "-"
                    + secrets.token_hex(4).upper()
                )

                # Create local order.
                cur.execute(
                    """
                    INSERT INTO orders
                    (
                        order_number,user_id,status,payment_status,payment_method,
                        subtotal,delivery_charge,discount_amount,tax_amount,total_amount,
                        recipient_name,recipient_phone,shipping_address_line1,
                        shipping_address_line2,shipping_landmark,shipping_city,
                        shipping_state,shipping_postal_code,shipping_country,customer_note
                    )
                    VALUES (
                        %s,%s,'pending','pending',%s,%s,%s,%s,0,%s,
                        %s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                    )
                    """,
                    (
                        order_number,
                        g.user["id"],
                        payment_method,
                        current_subtotal,
                        delivery_charge,
                        discount,
                        total,
                        recipient_name,
                        phone,
                        line1,
                        line2 or None,
                        landmark or None,
                        city,
                        state,
                        postal_code,
                        country,
                        customer_note or None
                    )
                )

                order_id = cur.lastrowid

                # Save or update the customer's delivery address.
                # This is inside the order transaction, so it rolls back
                # automatically if order placement fails.

                # The address used for this successful checkout becomes
                # the customer's new default address. This is inside the
                # order transaction and rolls back if checkout fails.
                cur.execute(
                    "UPDATE addresses SET is_default=0 WHERE user_id=%s",
                    (g.user["id"],)
                )

                cur.execute(
                    """
                    SELECT id, is_default
                    FROM addresses
                    WHERE user_id=%s
                      AND phone=%s
                      AND address_line1=%s
                      AND postal_code=%s
                      AND city=%s
                      AND state=%s
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (
                        g.user["id"],
                        phone,
                        line1,
                        postal_code,
                        city,
                        state
                    )
                )

                existing_address = cur.fetchone()

                if existing_address:
                    # Update the existing saved address instead of creating
                    # another duplicate entry.
                    cur.execute(
                        """
                        UPDATE addresses
                        SET recipient_name=%s,
                            address_line2=%s,
                            landmark=%s,
                            country=%s,
                            is_default=1
                        WHERE id=%s AND user_id=%s
                        """,
                        (
                            recipient_name,
                            line2 or None,
                            landmark or None,
                            country,
                            existing_address["id"],
                            g.user["id"]
                        )
                    )
                else:
                    # The newly entered checkout address becomes default.
                    make_default = 1

                    cur.execute(
                        """
                        INSERT INTO addresses
                        (
                            user_id,
                            recipient_name,
                            phone,
                            address_line1,
                            address_line2,
                            landmark,
                            city,
                            state,
                            postal_code,
                            country,
                            address_type,
                            is_default
                        )
                        VALUES (
                            %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'home',%s
                        )
                        """,
                        (
                            g.user["id"],
                            recipient_name,
                            phone,
                            line1,
                            line2 or None,
                            landmark or None,
                            city,
                            state,
                            postal_code,
                            country,
                            make_default
                        )
                    )

                # Persist immutable combo-discount snapshots for the order.
                for combo, combo_products, combo_subtotal in verified_combos:
                    combo_amount = _combo_discount_amount(
                        combo_subtotal, combo["discount_type"], combo["discount_value"]
                    )
                    cur.execute(
                        """INSERT INTO order_combo_discounts
                           (order_id,offer_id,offer_title,discount_type,discount_value,
                            combo_subtotal,discount_amount)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                        (order_id, combo["offer_id"], combo["title"], combo["discount_type"],
                         combo["discount_value"], combo_subtotal, combo_amount)
                    )
                    order_combo_id = cur.lastrowid
                    for cp in combo_products:
                        cur.execute(
                            """INSERT INTO order_combo_discount_items
                               (order_combo_discount_id,product_id,product_name,quantity,unit_price)
                               VALUES (%s,%s,%s,%s,%s)""",
                            (order_combo_id, cp["product_id"], cp["name"], cp["quantity"], cp["price"])
                        )

                # Persist immutable special-discount snapshots for this order.
                for special in special_applications:
                    if special["discount_amount"] <= Decimal("0.00"):
                        continue

                    cur.execute(
                        """INSERT INTO order_special_discounts
                           (order_id,offer_id,offer_title,discount_type,discount_value,
                            eligible_subtotal,discount_amount)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                        (
                            order_id,
                            special["offer_id"],
                            special["title"],
                            special["discount_type"],
                            special["discount_value"],
                            special["eligible_subtotal"],
                            special["discount_amount"]
                        )
                    )
                    order_special_id = cur.lastrowid

                    for special_item in special["items"]:
                        if special_item["discount_amount"] <= Decimal("0.00"):
                            continue

                        cur.execute(
                            """INSERT INTO order_special_discount_items
                               (order_special_discount_id,product_id,product_name,
                                quantity,unit_price,discount_per_unit,discount_amount)
                               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                            (
                                order_special_id,
                                special_item["product_id"],
                                special_item["product_name"],
                                special_item["quantity"],
                                special_item["unit_price"],
                                special_item["discount_per_unit"],
                                special_item["discount_amount"]
                            )
                        )

                # Save order items.
                for item in locked_items:
                    line_total = (
                        Decimal(str(item["price"])) * int(item["quantity"])
                    )

                    cur.execute(
                        """
                        INSERT INTO order_items
                        (
                            order_id,product_id,product_name,product_sku,
                            product_image_url,unit_price,unit_label,quantity,line_total
                        )
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """,
                        (
                            order_id,
                            item["product_id"],
                            item["name"],
                            item.get("sku"),
                            item.get("image_url"),
                            item["price"],
                            item["unit_label"],
                            item["quantity"],
                            line_total
                        )
                    )

                provider_order_id = None

                # Create Razorpay gateway order for online payments.
                if payment_method == "razorpay":
                    gateway_order = razorpay_client.order.create(
                        {
                            "amount": int(total * 100),
                            "currency": "INR",
                            "receipt": order_number,
                            "notes": {
                                "local_order_id": str(order_id),
                                "order_number": order_number
                            }
                        }
                    )

                    provider_order_id = gateway_order["id"]

                # COD: deduct stock immediately.
                if payment_method == "cod":
                    for item in locked_items:
                        cur.execute(
                            """
                            UPDATE products
                            SET stock_quantity=stock_quantity-%s
                            WHERE id=%s AND stock_quantity>=%s
                            """,
                            (
                                item["quantity"],
                                item["product_id"],
                                item["quantity"]
                            )
                        )

                        if cur.rowcount != 1:
                            raise ValueError(
                                f"Stock changed for {item['name']}. Please try again."
                            )

                        cur.execute(
                            """
                            INSERT INTO inventory_movements
                            (
                                product_id,user_id,movement_type,quantity_change,
                                stock_after,reference_type,reference_id,note
                            )
                            SELECT id,%s,'sale',-%s,stock_quantity,
                                   'order',%s,%s
                            FROM products
                            WHERE id=%s
                            """,
                            (
                                g.user["id"],
                                item["quantity"],
                                order_id,
                                "Customer order",
                                item["product_id"]
                            )
                        )

                # Save payment record.
                cur.execute(
                    """
                    INSERT INTO payments
                    (
                        order_id,provider,provider_order_id,
                        amount,currency,status
                    )
                    VALUES (%s,%s,%s,%s,'INR','created')
                    """,
                    (
                        order_id,
                        payment_method,
                        provider_order_id,
                        total
                    )
                )

                # The order now owns its combo snapshot. Remove cart applications
                # for both payment methods so a pending Razorpay order cannot reuse them.
                if payment_method == "razorpay":
                    cur.execute(
                        "DELETE FROM cart_combo_applications WHERE cart_id=%s",
                        (cart_id,)
                    )

                # COD completes checkout immediately.
                # Razorpay waits for verified payment.
                if payment_method == "cod":
                    if coupon_id:
                        cur.execute(
                            "UPDATE coupons SET used_count=used_count+1 WHERE id=%s",
                            (coupon_id,)
                        )

                    cur.execute(
                        "DELETE FROM cart_combo_applications WHERE cart_id=%s",
                        (cart_id,)
                    )
                    cur.execute(
                        "DELETE FROM cart_items WHERE cart_id=%s",
                        (cart_id,)
                    )

                    cur.execute(
                        """
                        INSERT INTO notifications
                        (user_id,title,message,link_url)
                        VALUES (%s,%s,%s,%s)
                        """,
                        (
                            g.user["id"],
                            "Order placed",
                            f"Your order {order_number} has been placed successfully.",
                            url_for("my_order_detail", order_id=order_id)
                        )
                    )

            # Commit order before attempting email delivery.
            db.commit()

        except ValueError as exc:
            db.rollback()
            flash(str(exc), "warning")
            return redirect(url_for("cart"))

        except Exception:
            db.rollback()
            current_app.logger.exception("Checkout failed")
            flash(
                "We could not place your order. No payment was taken; please try again.",
                "danger"
            )
            return redirect(url_for("checkout"))

        # Send COD confirmation and PDF invoice only after successful commit.
        # Email errors are handled inside _send_order_emails.
        if payment_method == "cod":
            _send_order_emails(order_id, event_type="placed")

        if payment_method == "razorpay":
            flash(
                "Your order is ready. Complete the online payment to confirm it.",
                "info"
            )
            return redirect(
                url_for("razorpay_payment", order_id=order_id)
            )

        flash(f"Order {order_number} placed successfully!", "success")
        return redirect(
            url_for("my_order_detail", order_id=order_id)
        )

    return render_template(
        "user/checkout.html",
        items=items,
        subtotal=subtotal,
        addresses=saved_addresses,
        combo_savings=combo_discount,
        combo_applications=combo_applications,
        special_applications=special_applications,
        special_savings=special_savings,
        payable_subtotal=max(Decimal("0.00"), subtotal - combo_discount - special_savings)
    )


@app.get("/razorpay/payment/<int:order_id>")
@login_required
def razorpay_payment(order_id):
    if g.user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))

    order = query_one(
        """
        SELECT
            o.id,
            o.order_number,
            o.total_amount,
            o.payment_status,
            p.provider_order_id,
            p.amount,
            p.currency,
            p.status AS gateway_status
        FROM orders o
        JOIN payments p ON p.order_id=o.id
        WHERE o.id=%s
          AND o.user_id=%s
          AND o.payment_method='razorpay'
          AND p.provider='razorpay'
        ORDER BY p.id DESC
        LIMIT 1
        """,
        (order_id, g.user["id"])
    )

    if not order:
        abort(404)

    if order["payment_status"] == "paid":
        flash("This order has already been paid.", "info")
        return redirect(url_for("my_order_detail", order_id=order_id))

    if not order["provider_order_id"]:
        flash("Payment session is not available. Please contact support.", "danger")
        return redirect(url_for("my_order_detail", order_id=order_id))

    return render_template(
        "user/razorpay_payment.html",
        order=order,
        razorpay_key_id=RAZORPAY_KEY_ID
    )


@app.post("/razorpay/verify/<int:order_id>")
@login_required
def razorpay_verify(order_id):
    if g.user["role"] == "admin":
        return redirect(url_for("admin_dashboard"))

    payment_id = request.form.get("razorpay_payment_id", "").strip()
    submitted_order_id = request.form.get("razorpay_order_id", "").strip()
    signature = request.form.get("razorpay_signature", "").strip()

    if not payment_id or not submitted_order_id or not signature:
        flash("Payment verification details are incomplete.", "danger")
        return redirect(url_for("my_order_detail", order_id=order_id))

    # Load the customer's own Razorpay order and payment.
    record = query_one(
        """
        SELECT
            o.id, o.user_id, o.order_number, o.total_amount,
            o.payment_status, o.payment_method, o.coupon_id,
            p.id AS payment_record_id,
            p.provider_order_id, p.amount, p.currency
        FROM orders o
        JOIN payments p ON p.order_id = o.id
        WHERE o.id = %s
          AND o.user_id = %s
          AND o.payment_method = 'razorpay'
          AND p.provider = 'razorpay'
        ORDER BY p.id DESC
        LIMIT 1
        """,
        (order_id, g.user["id"])
    )

    if not record:
        abort(404)

    if record["payment_status"] == "paid":
        flash("This order has already been paid.", "info")
        return redirect(url_for("my_order_detail", order_id=order_id))

    stored_order_id = record["provider_order_id"]

    if not stored_order_id or submitted_order_id != stored_order_id:
        flash("Payment order ID did not match.", "danger")
        return redirect(url_for("my_order_detail", order_id=order_id))

    expected_amount = int(
        Decimal(str(record["amount"])) * 100
    )

    order_amount = int(
        Decimal(str(record["total_amount"])) * 100
    )

    if expected_amount != order_amount or record["currency"] != "INR":
        current_app.logger.error(
            "Razorpay amount/currency mismatch for order %s", order_id
        )
        flash("Payment amount verification failed. Please contact support.", "danger")
        return redirect(url_for("my_order_detail", order_id=order_id))

    # Verify Razorpay's signature on the server.
    try:
        razorpay_client.utility.verify_payment_signature({
            "razorpay_order_id": stored_order_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": signature
        })
    except Exception:
        current_app.logger.exception(
            "Razorpay signature verification failed for order %s", order_id
        )
        flash("Payment could not be verified. Please contact support.", "danger")
        return redirect(url_for("my_order_detail", order_id=order_id))

    # Fetch payment directly from Razorpay; never trust browser data alone.
    try:
        gateway_payment = razorpay_client.payment.fetch(payment_id)

        if gateway_payment.get("order_id") != stored_order_id:
            raise ValueError("Gateway order ID mismatch.")

        if int(gateway_payment.get("amount", 0)) != expected_amount:
            raise ValueError("Gateway payment amount mismatch.")

        if gateway_payment.get("currency") != "INR":
            raise ValueError("Gateway currency mismatch.")

        # Capture an authorized payment if automatic capture is not enabled.
        if gateway_payment.get("status") == "authorized":
            razorpay_client.payment.capture(payment_id, expected_amount)
            gateway_payment = razorpay_client.payment.fetch(payment_id)

        if gateway_payment.get("status") != "captured":
            flash(
                "Payment is not captured yet. Please wait and check your order.",
                "warning"
            )
            return redirect(url_for("my_order_detail", order_id=order_id))

    except Exception:
        current_app.logger.exception(
            "Razorpay payment status check failed for order %s", order_id
        )
        flash(
            "We could not confirm the payment status. Please check your order before retrying.",
            "warning"
        )
        return redirect(url_for("my_order_detail", order_id=order_id))

    # Payment is captured. Now update the database atomically.
    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, order_number, payment_status,
                       payment_method, coupon_id
                FROM orders
                WHERE id = %s AND user_id = %s
                FOR UPDATE
                """,
                (order_id, g.user["id"])
            )
            locked_order = cur.fetchone()

            cur.execute(
                """
                SELECT id, provider_order_id, provider_payment_id,
                       amount, currency, status
                FROM payments
                WHERE id = %s AND order_id = %s
                FOR UPDATE
                """,
                (record["payment_record_id"], order_id)
            )
            locked_payment = cur.fetchone()

            if not locked_order or not locked_payment:
                raise ValueError("Order or payment record not found.")

            if locked_order["payment_status"] == "paid":
                db.commit()
                flash("This order has already been paid.", "info")
                return redirect(
                    url_for("my_order_detail", order_id=order_id)
                )

            if (
                locked_order["payment_method"] != "razorpay"
                or locked_payment["provider_order_id"] != stored_order_id
                or locked_payment["provider_payment_id"] not in (None, payment_id)
            ):
                raise ValueError("Payment record does not match.")

            # Lock all ordered products and check stock before deducting.
            cur.execute(
                """
                SELECT product_id, product_name, quantity
                FROM order_items
                WHERE order_id = %s AND product_id IS NOT NULL
                """,
                (order_id,)
            )
            order_items = cur.fetchall()

            stock_problem = None

            for item in order_items:
                cur.execute(
                    """
                    SELECT id, stock_quantity
                    FROM products
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (item["product_id"],)
                )
                product = cur.fetchone()

                if (
                    not product
                    or int(product["stock_quantity"]) < int(item["quantity"])
                ):
                    stock_problem = item["product_name"]
                    break

            # Record the captured payment even if stock needs manual review.
            cur.execute(
                """
                UPDATE payments
                SET provider_payment_id = %s,
                    provider_signature = %s,
                    status = 'captured',
                    paid_at = NOW()
                WHERE id = %s
                """,
                (
                    payment_id,
                    signature,
                    locked_payment["id"]
                )
            )

            if stock_problem:
                cur.execute(
                    """
                    UPDATE orders
                    SET payment_status = 'paid',
                        admin_note = %s
                    WHERE id = %s
                    """,
                    (
                        "Razorpay payment captured. Stock unavailable for "
                        + str(stock_problem)
                        + ". Manual review/refund required.",
                        order_id
                    )
                )

                notification_title = "Payment received - review required"
                notification_message = (
                    f"Payment for order {locked_order['order_number']} "
                    "was received. Stock needs manual review."
                )

            else:
                # Deduct stock only after successful payment verification.
                for item in order_items:
                    cur.execute(
                        """
                        UPDATE products
                        SET stock_quantity = stock_quantity - %s
                        WHERE id = %s AND stock_quantity >= %s
                        """,
                        (
                            item["quantity"],
                            item["product_id"],
                            item["quantity"]
                        )
                    )

                    if cur.rowcount != 1:
                        raise ValueError(
                            "Stock changed during payment confirmation."
                        )

                    cur.execute(
                        """
                        INSERT INTO inventory_movements
                        (
                            product_id, user_id, movement_type,
                            quantity_change, stock_after,
                            reference_type, reference_id, note
                        )
                        SELECT id, %s, 'sale', -%s, stock_quantity,
                               'order', %s, %s
                        FROM products
                        WHERE id = %s
                        """,
                        (
                            g.user["id"],
                            item["quantity"],
                            order_id,
                            "Razorpay paid order",
                            item["product_id"]
                        )
                    )

                cur.execute(
                    """
                    UPDATE orders
                    SET payment_status = 'paid',
                        status = 'confirmed'
                    WHERE id = %s
                    """,
                    (order_id,)
                )

                notification_title = "Payment successful"
                notification_message = (
                    f"Payment received for order {locked_order['order_number']}. "
                    "Your order is confirmed."
                )

            # Remove any remaining combo applications associated with this customer's cart.
            cur.execute(
                "DELETE cca FROM cart_combo_applications cca JOIN carts c ON c.id=cca.cart_id WHERE c.user_id=%s",
                (g.user["id"],)
            )

            # Count coupon usage only after successful payment.
            if locked_order["coupon_id"]:
                cur.execute(
                    """
                    UPDATE coupons
                    SET used_count = used_count + 1
                    WHERE id = %s
                    """,
                    (locked_order["coupon_id"],)
                )

            # Remove only cart items that still match this order's quantities.
            cur.execute(
                """
                DELETE ci
                FROM cart_items ci
                JOIN carts c ON c.id = ci.cart_id
                JOIN order_items oi ON oi.product_id = ci.product_id
                WHERE c.user_id = %s
                  AND oi.order_id = %s
                  AND ci.quantity = oi.quantity
                """,
                (g.user["id"], order_id)
            )

            cur.execute(
                """
                INSERT INTO notifications
                (user_id, title, message, link_url)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    g.user["id"],
                    notification_title,
                    notification_message,
                    url_for("my_order_detail", order_id=order_id)
                )
            )

        db.commit()

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Razorpay payment database update failed for order %s", order_id
        )
        flash(
            "Payment was received, but order confirmation needs support review. "
            "Please do not pay again.",
            "warning"
        )
        return redirect(url_for("my_order_detail", order_id=order_id))

    #send emails after successfull databse commit.
    if stock_problem:
        _send_order_emails(order_id, event_type="stock_review")
    else:
        _send_order_emails(order_id, event_type="placed")
    if stock_problem:
        flash(
            "Payment received. Your order needs stock review by our team.",
            "warning"
        )
    else:
        flash("Payment successful! Your order is confirmed.", "success")

    return redirect(url_for("my_order_detail", order_id=order_id))

# ============================================================
# CUSTOMER ORDERS AND TRACKING
# ============================================================



@app.post("/orders/<int:order_id>/cancel")
@login_required
def customer_request_order_cancellation(order_id):
    if g.user["role"] != "customer":
        abort(403)

    reason = (request.form.get("reason") or "").strip()

    if not reason:
        flash("Please enter a cancellation reason.", "warning")
        return redirect(url_for("my_order_detail", order_id=order_id))

    if len(reason) > 1000:
        flash("Cancellation reason must be 1000 characters or fewer.", "warning")
        return redirect(url_for("my_order_detail", order_id=order_id))

    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, status
                FROM orders
                WHERE id=%s AND user_id=%s
                FOR UPDATE
                """,
                (order_id, g.user["id"])
            )
            order = cur.fetchone()

            if not order:
                db.rollback()
                abort(404)

            if order["status"] in {"delivered", "cancelled", "refunded"}:
                db.rollback()
                flash("This order is no longer eligible for cancellation.", "warning")
                return redirect(url_for("my_order_detail", order_id=order_id))

            cur.execute(
                """
                SELECT id
                FROM order_cancellation_requests
                WHERE order_id=%s AND status='pending'
                LIMIT 1
                """,
                (order_id,)
            )

            if cur.fetchone():
                db.rollback()
                flash("A cancellation request is already pending for this order.", "info")
                return redirect(url_for("my_order_detail", order_id=order_id))

            cur.execute(
                """
                INSERT INTO order_cancellation_requests
                    (order_id, user_id, reason)
                VALUES (%s, %s, %s)
                """,
                (order_id, g.user["id"], reason)
            )

        db.commit()
        flash("Cancellation request submitted. It will be processed after admin review.", "success")

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Customer cancellation request failed for order %s", order_id
        )
        flash("Could not submit your cancellation request. Please try again.", "danger")

    return redirect(url_for("my_order_detail", order_id=order_id))

@app.get("/my-orders")
@login_required
def my_orders():
    if g.user["role"] == "admin":
        return redirect(url_for("admin_orders"))
    orders = query_all(
        "SELECT id,order_number,placed_at,total_amount,status,payment_status FROM orders WHERE user_id=%s ORDER BY placed_at DESC",
        (g.user["id"],)
    )
    return render_template("user/my_orders.html", orders=orders)



@app.get("/my-orders/<int:order_id>")
@login_required
def my_order_detail(order_id):
    if g.user["role"] == "admin":
        return redirect(url_for("admin_orders"))

    order = query_one(
        """
        SELECT
            id,
            user_id,
            order_number,
            status,
            payment_method,
            payment_status,
            subtotal,
            delivery_charge,
            discount_amount,
            tax_amount,
            total_amount,
            recipient_name,
            recipient_phone,
            shipping_address_line1,
            shipping_address_line2,
            shipping_landmark,
            shipping_city,
            shipping_state,
            shipping_postal_code,
            shipping_country,
            customer_note,
            placed_at
        FROM orders
        WHERE id = %s AND user_id = %s
        """,
        (order_id, g.user["id"])
    )

    if not order:
        abort(404)

    items = query_all(
        """
        SELECT *
        FROM order_items
        WHERE order_id = %s
        ORDER BY id
        """,
        (order_id,)
    )

    combo_savings, special_discounts, special_savings = (
        _get_order_discount_breakdown(order_id)
    )
    cancellation_request = query_one(
        """
        SELECT id, reason, status, requested_at, reviewed_at, admin_response
        FROM order_cancellation_requests
        WHERE order_id=%s AND user_id=%s
        ORDER BY id DESC
        LIMIT 1
        """,
        (order_id, g.user["id"])
    )

    return render_template(
        "user/my_order_details.html",
        order=order,
        items=items,
        combo_savings=combo_savings,
        special_discounts=special_discounts,
        special_savings=special_savings,
        cancellation_request=cancellation_request
    )

# ============================================================
# REAL-TIME CUSTOMER NOTIFICATIONS API
# ============================================================

@app.get("/api/notifications/latest")
@login_required
def api_latest_notifications():
    user_id = g.user["id"]

    rows = query_all(
        """
        SELECT id, title, message, link_url, is_read, created_at
        FROM notifications
        WHERE user_id = %s
        ORDER BY id DESC
        LIMIT 10
        """,
        (user_id,)
    )

    unread = query_one(
        """
        SELECT COUNT(*) AS total
        FROM notifications
        WHERE user_id = %s AND is_read = 0
        """,
        (user_id,)
    )

    return jsonify({
        "success": True,
        "notifications": [
            {
                "id": row["id"],
                "title": row["title"],
                "message": row["message"],
                "link_url": row["link_url"],
                "is_read": bool(row["is_read"]),
                "created_at": (
                    row["created_at"].isoformat()
                    if row["created_at"] else None
                )
            }
            for row in rows
        ],
        "unread_count": int((unread or {}).get("total", 0))
    })
# ============================================================
# CUSTOMER NOTIFICATIONS
# ============================================================

@app.get("/notifications")
@login_required
def notifications():
    rows = query_all("SELECT * FROM notifications WHERE user_id=%s ORDER BY created_at DESC LIMIT 100", (g.user["id"],))
    return render_template("user/notifications.html", notifications=rows)


@app.post("/notifications/<int:notification_id>/read")
@login_required
def mark_notification_read(notification_id):
    execute("UPDATE notifications SET is_read=1 WHERE id=%s AND user_id=%s", (notification_id,g.user["id"]))
    return redirect(request.referrer or url_for("notifications"))


@app.post("/notifications/read-all")
@login_required
def mark_all_notifications_read():
    execute("UPDATE notifications SET is_read=1 WHERE user_id=%s", (g.user["id"],))
    flash("All notifications marked as read.", "success")
    return redirect(url_for("notifications"))


# ============================================================
# ADMIN NOTIFICATION CAMPAIGNS
# ============================================================

@app.route("/admin/notifications", methods=["GET", "POST"])
@admin_required
def admin_notifications():
    customers = query_all(
        """
        SELECT id, full_name, email
        FROM users
        WHERE role = 'customer' AND is_active = 1
        ORDER BY full_name
        """
    )

    if request.method == "POST":
        recipient_type = (request.form.get("recipient_type") or "").strip()
        title = (request.form.get("title") or "").strip()
        message = (request.form.get("message") or "").strip()
        link_url = (request.form.get("link_url") or "/notifications").strip()

        if not title or len(title) > 160:
            flash("Title is required and must be within 160 characters.", "danger")
            return render_template(
                "admin/notifications.html",
                customers=customers
            )

        if not message or len(message) > 500:
            flash("Message is required and must be within 500 characters.", "danger")
            return render_template(
                "admin/notifications.html",
                customers=customers
            )

        # Only allow safe internal relative links.
        if (
            not link_url.startswith("/")
            or link_url.startswith("//")
            or "\\" in link_url
            or "\r" in link_url
            or "\n" in link_url
        ):
            flash("Please enter a valid internal website link.", "danger")
            return render_template(
                "admin/notifications.html",
                customers=customers
            )

        if recipient_type == "all":
            recipient_ids = [row["id"] for row in customers]

        elif recipient_type == "selected":
            raw_ids = request.form.getlist("customer_ids")
            try:
                selected_ids = list(dict.fromkeys(int(value) for value in raw_ids))
            except (TypeError, ValueError):
                flash("Invalid customer selection.", "danger")
                return render_template(
                    "admin/notifications.html",
                    customers=customers
                )

            if not selected_ids:
                flash("Please select at least one customer.", "warning")
                return render_template(
                    "admin/notifications.html",
                    customers=customers
                )

            placeholders = ",".join(["%s"] * len(selected_ids))
            valid_customers = query_all(
                f"""
                SELECT id
                FROM users
                WHERE role = 'customer'
                  AND is_active = 1
                  AND id IN ({placeholders})
                """,
                tuple(selected_ids)
            )
            recipient_ids = [row["id"] for row in valid_customers]

            if len(recipient_ids) != len(selected_ids):
                flash(
                    "Some selected customers are inactive or invalid. Please select again.",
                    "danger"
                )
                return render_template(
                    "admin/notifications.html",
                    customers=customers
                )

        else:
            flash("Please choose a valid recipient type.", "danger")
            return render_template(
                "admin/notifications.html",
                customers=customers
            )

        if not recipient_ids:
            flash("There are no active customers to notify.", "warning")
            return render_template(
                "admin/notifications.html",
                customers=customers
            )

        db = get_db()

        try:
            with db.cursor() as cur:
                for customer_id in recipient_ids:
                    cur.execute(
                        """
                        INSERT INTO notifications
                            (user_id, title, message, link_url)
                        VALUES (%s, %s, %s, %s)
                        """,
                        (customer_id, title, message, link_url)
                    )

            db.commit()

        except Exception:
            db.rollback()
            app.logger.exception("Admin notification campaign failed.")
            flash("Campaign could not be sent. No notifications were saved.", "danger")
            return render_template(
                "admin/notifications.html",
                customers=customers
            )

        flash(
            f"Notification sent successfully to {len(recipient_ids)} customer(s)!",
            "success"
        )
        return redirect(url_for("admin_notifications"))

    return render_template(
        "admin/notifications.html",
        customers=customers
    )

# ============================================================
# OFFERS AND SUBSCRIPTIONS
# ============================================================

@app.get("/offers")
@login_required
def customer_offers():
    rows = query_all(
        """SELECT * FROM offers WHERE is_active=1 AND archived_at IS NULL
           AND (starts_at IS NULL OR starts_at<=NOW())
           AND (ends_at IS NULL OR ends_at>=NOW()) ORDER BY created_at DESC"""
    )
    for offer in rows:
        offer["items"] = query_all(
            """SELECT oi.product_id,oi.quantity,p.name,p.price,p.unit_label,p.image_url
               FROM offer_items oi JOIN products p ON p.id=oi.product_id
               WHERE oi.offer_id=%s AND p.is_active=1 ORDER BY p.name""",
            (offer["id"],)
        )
        offer["combo_subtotal"] = sum(
            (Decimal(str(x["price"])) * int(x["quantity"]) for x in offer["items"]),
            Decimal("0.00")
        ).quantize(Decimal("0.01"))
        offer["combo_discount"] = _combo_discount_amount(
            offer["combo_subtotal"], offer["discount_type"], offer["discount_value"]
        ) if offer["offer_type"] == "combo" else Decimal("0.00")
        offer["combo_price"] = max(
            Decimal("0.00"), offer["combo_subtotal"] - offer["combo_discount"]
        ).quantize(Decimal("0.01"))
        offer["is_available"] = offer["offer_type"] != "combo" or len(offer["items"]) >= 2
    coupons = query_all(
        """SELECT code,discount_type,discount_value,min_order_amount,max_discount,ends_at
           FROM coupons WHERE is_active=1 AND (starts_at IS NULL OR starts_at<=NOW())
           AND (ends_at IS NULL OR ends_at>=NOW())
           AND (usage_limit IS NULL OR used_count<usage_limit) ORDER BY created_at DESC"""
    )
    return render_template("user/offers.html", offers=rows, coupons=coupons)


def _subscription_money(value):
    """Round money safely to two decimal places."""
    return Decimal(str(value)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP
    )


def _subscription_schedule_dates(start_date, end_date, frequency):
    """Generate inclusive daily or alternate-day delivery dates."""
    if frequency not in {"daily", "alternate_days"}:
        raise ValueError("Invalid subscription frequency.")

    step = 1 if frequency == "daily" else 2
    dates = []
    current = start_date

    while current <= end_date:
        dates.append(current)
        current += timedelta(days=step)

    return dates


def _subscription_calculate_item(product, requested_quantity, requested_unit):
    """
    Calculate subscription price using the actual product package price.

    Supports:
      ml <-> litre
      g <-> kg
      whole package quantities for other products
    """
    try:
        quantity = Decimal(str(requested_quantity))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Enter a valid product quantity.")

    if not quantity.is_finite() or quantity <= 0:
        raise ValueError("Quantity must be greater than zero.")

    if quantity > Decimal("100000"):
        raise ValueError("Requested quantity is too large.")

    if quantity != quantity.quantize(Decimal("0.001")):
        raise ValueError("Maximum quantity precision is 3 decimal places.")

    package_price = Decimal(str(product["price"]))
    package_quantity = product.get("package_quantity")
    package_measure = (product.get("package_measure") or "").lower().strip()

    unit = str(requested_unit or "").lower().strip()

    if package_price < 0:
        raise ValueError("Invalid product price.")

    # Volume products: ml or litre.
    if package_measure == "ml":
        conversions = {
            "ml": Decimal("1"),
            "l": Decimal("1000"),
            "litre": Decimal("1000"),
            "liter": Decimal("1000"),
        }
        if unit not in conversions:
            raise ValueError("Choose ml or litre for this product.")

        if not package_quantity or int(package_quantity) <= 0:
            raise ValueError("Product package information is incomplete.")

        base_quantity = quantity * conversions[unit]
        package_base_quantity = Decimal(str(package_quantity))

    # Weight products: grams or kilograms.
    elif package_measure == "g":
        conversions = {
            "g": Decimal("1"),
            "kg": Decimal("1000"),
        }
        if unit not in conversions:
            raise ValueError("Choose grams or kilograms for this product.")

        if not package_quantity or int(package_quantity) <= 0:
            raise ValueError("Product package information is incomplete.")

        base_quantity = quantity * conversions[unit]
        package_base_quantity = Decimal(str(package_quantity))

    # Other products: whole packages only.
    else:
        expected_unit = str(product.get("unit_label") or "piece").lower().strip()

        if unit != expected_unit:
            raise ValueError(
                "Choose the package unit: " + expected_unit
            )

        if quantity != quantity.to_integral_value():
            raise ValueError("This product supports whole packages only.")

        base_quantity = quantity
        package_base_quantity = Decimal("1")

    amount = _subscription_money(
        (base_quantity / package_base_quantity) * package_price
    )

    return {
        "requested_quantity": quantity,
        "requested_unit": unit,
        "quantity_in_base_unit": base_quantity,
        "package_price": package_price,
        "per_delivery_amount": amount,
    }

# ============================================================
# KIYARA MONTHLY SUBSCRIPTIONS (multi-product)
# ============================================================

SUBSCRIPTION_FIXED_CHARGE = Decimal("5.00")
SUBSCRIPTION_TAX_RATE = Decimal("0.0000")  # No tax rate is configured in site_settings yet.


def _subscription_notify(user_id, title, message, link_url=None):
    if not user_id:
        return
    execute(
        """INSERT INTO notifications (user_id,title,message,link_url)
           VALUES (%s,%s,%s,%s)""",
        (user_id, title[:160], message[:500], link_url),
    )


def _subscription_notify_admins(title, message, link_url=None):
    admins = query_all("SELECT id FROM users WHERE role='admin'")
    for admin in admins:
        _subscription_notify(admin["id"], title, message, link_url)


def _subscription_plan_items(subscription_id):
    return query_all(
        """SELECT * FROM subscription_items
           WHERE subscription_id=%s AND is_active=1 ORDER BY id""",
        (subscription_id,),
    )


def _subscription_invoice_pdf(subscription_id):
    """Create a compact booking/settlement PDF invoice in memory."""
    plan = query_one(
        """SELECT sp.*,u.full_name AS customer_name,u.email AS customer_email
           FROM subscription_plans sp JOIN users u ON u.id=sp.user_id
           WHERE sp.id=%s""", (subscription_id,)
    )
    if not plan:
        raise ValueError("Subscription not found")
    items = _subscription_plan_items(subscription_id)
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=18*mm,
                            leftMargin=18*mm, topMargin=18*mm, bottomMargin=34*mm)
    styles = getSampleStyleSheet()
    story = [Paragraph("KIYARA DAIRY", styles["Title"]),
             Paragraph("SUBSCRIPTION INVOICE", styles["Heading2"]), Spacer(1, 10)]
    story.append(Paragraph(
        f"Subscription: {escape(str(plan['subscription_number']))}<br/>"
        f"Customer: {escape(str(plan.get('customer_name') or ''))}<br/>"
        f"Period: {escape(str(plan['start_date']))} to {escape(str(plan['end_date']))}<br/>"
        f"Frequency: {escape(str(plan['frequency']).replace('_', ' ').title())}<br/>"
        f"Payment: {escape(str(plan['payment_method']).upper())}", styles["Normal"]))
    data = [["Product", "Quantity / delivery", "Per delivery", "Deliveries", "Period total"]]
    for item in items:
        data.append([str(item["product_name"]),
                     f"{item['requested_quantity']} {item['requested_unit']}",
                     f"Rs. {Decimal(str(item['per_delivery_amount'])):.2f}",
                     str(item["planned_delivery_count"]),
                     f"Rs. {Decimal(str(item['planned_total_amount'])):.2f}"])
    table = Table(data, repeatRows=1, colWidths=[48*mm, 37*mm, 28*mm, 20*mm, 32*mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0,0),(-1,0), colors.HexColor("#166534")),
        ("TEXTCOLOR", (0,0),(-1,0), colors.white),
        ("GRID", (0,0),(-1,-1), .4, colors.grey),
        ("PADDING", (0,0),(-1,-1), 5),
        ("VALIGN", (0,0),(-1,-1), "MIDDLE"),
    ]))
    story += [Spacer(1, 12), table, Spacer(1, 12)]
    totals = [
        ["Product subtotal", f"Rs. {Decimal(str(plan['subtotal'])):.2f}"],
        ["Fixed Subscription Charge (one time)", f"Rs. {Decimal(str(plan['fixed_subscription_charge'])):.2f}"],
        ["Tax", f"Rs. {Decimal(str(plan['tax_amount'])):.2f}"],
        ["Delivery charge", f"Rs. {Decimal(str(plan['delivery_charge'])):.2f}"],
        ["Total payable", f"Rs. {Decimal(str(plan['total_amount'])):.2f}"],
    ]
    totals_table = Table(totals, colWidths=[95*mm, 45*mm], hAlign="RIGHT")
    totals_table.setStyle(TableStyle([("GRID",(0,0),(-1,-1),.4,colors.grey),
                                      ("PADDING",(0,0),(-1,-1),6),
                                      ("FONTNAME",(0,-1),(-1,-1),"Helvetica-Bold")]))
    story.append(totals_table)
    story.append(Spacer(1, 14))
    story.append(Paragraph("This invoice is a subscription booking estimate. Actual COD settlement is based on delivered quantities.", styles["Normal"]))
    doc.build(
        story,
        onFirstPage=_draw_kiyara_invoice_stamp,
        onLaterPages=_draw_kiyara_invoice_stamp,
    )
    buffer.seek(0)
    return buffer.getvalue(), plan


def _send_subscription_email(subscription_id, subject, message):
    """Best-effort customer + admin email with the subscription PDF attached."""
    try:
        pdf_bytes, plan = _subscription_invoice_pdf(subscription_id)
        host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
        port = int(os.getenv("MAIL_PORT", "587"))
        username = (os.getenv("MAIL_USERNAME") or "").strip()
        password = (os.getenv("MAIL_PASSWORD") or "").strip()
        sender = (os.getenv("MAIL_DEFAULT_SENDER") or username).strip()
        if not (username and password and sender):
            current_app.logger.warning("Subscription email skipped: SMTP settings missing.")
            return
        recipients = []
        if plan.get("customer_email"):
            recipients.append(plan["customer_email"])
        admin_email = "kiyaratonemilk@gmail.com"
        if admin_email not in recipients:
            recipients.append(admin_email)
        for recipient in recipients:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = sender
            msg["To"] = recipient
            msg.set_content(message)
            msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf",
                               filename=f"{plan['subscription_number']}.pdf")
            if os.getenv("MAIL_USE_SSL", "0").strip() == "1" or port == 465:
                with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=20) as server:
                    server.login(username, password)
                    server.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=20) as server:
                    server.ehlo(); server.starttls(context=ssl.create_default_context()); server.ehlo()
                    server.login(username, password)
                    server.send_message(msg)
    except Exception:
        current_app.logger.exception("Subscription email failed for subscription %s", subscription_id)


@app.route("/subscriptions", methods=["GET", "POST"])
@login_required
def subscriptions():
    if g.user["role"] == "admin":
        return redirect(url_for("admin_subscriptions"))

    if request.method == "POST":
        try:
            frequency = (request.form.get("frequency") or "").strip()
            payment_method = (request.form.get("payment_method") or "").strip().lower()
            start_date = datetime.strptime(request.form.get("start_date", ""), "%Y-%m-%d").date()
            end_date = datetime.strptime(request.form.get("end_date", ""), "%Y-%m-%d").date()
            address_id = request.form.get("address_id", type=int)
            note = (request.form.get("customer_note") or "").strip()[:500]
            today = datetime.now().date()
            if frequency not in {"daily", "alternate_days"}:
                raise ValueError("Choose Daily or Alternate Days.")
            if payment_method not in {"cod", "razorpay"}:
                raise ValueError("Choose COD or Razorpay.")
            if start_date < today or end_date < start_date:
                raise ValueError("Choose a valid future start date and end date.")
            if (end_date - start_date).days > 365:
                raise ValueError("A subscription period cannot exceed 366 calendar days.")
            dates = _subscription_schedule_dates(start_date, end_date, frequency)
            address = query_one("SELECT * FROM addresses WHERE id=%s AND user_id=%s", (address_id, g.user["id"])) if address_id else None
            if not address:
                raise ValueError("Please select one of your saved delivery addresses.")
            product_ids = request.form.getlist("product_id[]")
            quantities = request.form.getlist("requested_quantity[]")
            units = request.form.getlist("requested_unit[]")
            if not product_ids or not (len(product_ids) == len(quantities) == len(units)):
                raise ValueError("Add at least one product with its quantity.")
            if len(product_ids) > 30:
                raise ValueError("You can add up to 30 products in one subscription.")

            selected = []
            seen = set()
            subtotal = Decimal("0.00")
            for raw_id, raw_qty, raw_unit in zip(product_ids, quantities, units):
                product_id = int(raw_id)
                if product_id in seen:
                    raise ValueError("A product can be added only once. Change its quantity instead.")
                seen.add(product_id)
                product = query_one(
                    """SELECT p.id,p.name,p.price,p.unit_label,p.package_type,p.package_quantity,
                              p.package_measure,p.stock_quantity,p.is_active,c.name AS category_name
                       FROM products p LEFT JOIN categories c ON c.id=p.category_id
                       WHERE p.id=%s AND p.is_active=1 AND p.stock_quantity>0""", (product_id,))
                if not product:
                    raise ValueError("One selected product is unavailable. Refresh and try again.")
                calc = _subscription_calculate_item(product, raw_qty, raw_unit)
                line_total = _subscription_money(calc["per_delivery_amount"] * len(dates))
                subtotal += line_total
                selected.append((product, calc, line_total))
            subtotal = _subscription_money(subtotal)
            daily_subtotal = _subscription_money(sum((x[1]["per_delivery_amount"] for x in selected), Decimal("0.00")))
            fixed_charge = SUBSCRIPTION_FIXED_CHARGE
            tax_amount = _subscription_money(subtotal * SUBSCRIPTION_TAX_RATE)
            delivery_charge = Decimal("0.00")
            total_amount = _subscription_money(subtotal + fixed_charge + tax_amount + delivery_charge)
            number = "KYS-" + datetime.now().strftime("%y%m%d") + "-" + secrets.token_hex(3).upper()

            db = get_db()
            try:
                with db.cursor() as cur:
                    cur.execute(
                        """INSERT INTO subscription_plans
                           (subscription_number,user_id,status,frequency,start_date,end_date,next_delivery_date,
                            payment_method,payment_status,subtotal,fixed_subscription_charge,tax_rate,tax_amount,
                            delivery_charge,total_amount,amount_paid,amount_due,delivered_value,refund_due,address_id,
                            recipient_name,recipient_phone,address_line1,address_line2,landmark,city,district,state,
                            postal_code,country,customer_note)
                           VALUES (%s,%s,'pending_approval',%s,%s,%s,%s,%s,'unpaid',%s,%s,%s,%s,%s,%s,0,%s,0,0,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (number,g.user["id"],frequency,start_date,end_date,dates[0],payment_method,
                         subtotal,fixed_charge,SUBSCRIPTION_TAX_RATE,tax_amount,delivery_charge,total_amount,
                         (total_amount if payment_method == "razorpay" else Decimal("0.00")),address_id,address["recipient_name"],address["phone"],address["address_line1"],
                         address.get("address_line2"),address.get("landmark"),address["city"],address.get("district"),
                         address["state"],address["postal_code"],address.get("country") or "India",note))
                    subscription_id = cur.lastrowid
                    for product, calc, line_total in selected:
                        cur.execute(
                            """INSERT INTO subscription_items
                               (subscription_id,product_id,product_name,package_type,package_quantity,package_measure,
                                requested_quantity,requested_unit,quantity_in_base_unit,package_price,per_delivery_amount,
                                planned_delivery_count,planned_total_amount,is_active,effective_from)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                            (subscription_id,product["id"],product["name"],product.get("package_type"),
                             product.get("package_quantity"),product.get("package_measure"),calc["requested_quantity"],
                             calc["requested_unit"],calc["quantity_in_base_unit"],calc["package_price"],
                             calc["per_delivery_amount"],len(dates),line_total,start_date))
                        item_id = cur.lastrowid
                        for index, delivery_date in enumerate(dates):
                            # One-time fixed charge is assigned to the first scheduled service only.
                            first_charge = fixed_charge if index == 0 else Decimal("0.00")
                            cur.execute(
                                """INSERT INTO subscription_deliveries
                                   (subscription_id,scheduled_date,status,product_subtotal,fixed_subscription_charge,
                                    tax_amount,delivery_charge,actual_total,cod_collection_status)
                                   VALUES (%s,%s,'scheduled',%s,%s,%s,0,0,'not_applicable')
                                   ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)""",
                                (subscription_id,delivery_date,daily_subtotal,
                                 first_charge,tax_amount if index == 0 else Decimal("0.00")))
                            delivery_id = cur.lastrowid
                            cur.execute(
                                """INSERT INTO subscription_delivery_items
                                   (delivery_id,subscription_item_id,product_id,product_name,planned_quantity,
                                    actual_quantity,unit,unit_price,line_total,item_status)
                                   VALUES (%s,%s,%s,%s,%s,0,%s,%s,%s,'pending')""",
                                (delivery_id,item_id,product["id"],product["name"],calc["requested_quantity"],
                                 calc["requested_unit"],calc["per_delivery_amount"],calc["per_delivery_amount"]))
                db.commit()
            except Exception:
                db.rollback()
                raise

            _subscription_notify(g.user["id"], "Subscription request received",
                                 f"Your subscription {number} is waiting for admin approval.", "/subscriptions")
            _subscription_notify_admins("New subscription request", f"{number} is awaiting approval.", "/admin/subscriptions")
            _send_subscription_email(subscription_id, f"KIYARA Dairy - Subscription {number} received",
                                     f"We received your subscription request {number}. It is pending admin approval. Please find the booking estimate attached.")
            flash(f"Subscription {number} submitted. It will start after admin approval.", "success")
            return redirect(url_for("subscriptions"))
        except (ValueError, InvalidOperation, TypeError) as exc:
            flash(str(exc), "danger")
        except Exception:
            current_app.logger.exception("Subscription booking failed")
            flash("Subscription could not be saved. Please try again or contact support.", "danger")

    rows = query_all(
        """SELECT * FROM subscription_plans WHERE user_id=%s ORDER BY created_at DESC""",
        (g.user["id"],))
    for row in rows:
        row["items"] = _subscription_plan_items(row["id"])
    products = query_all(
        """SELECT p.id,p.name,p.price,p.unit_label,p.package_type,p.package_quantity,p.package_measure,
                  p.image_url,c.name AS category_name
           FROM products p LEFT JOIN categories c ON c.id=p.category_id
           WHERE p.is_active=1 AND p.stock_quantity>0 ORDER BY c.display_order,c.name,p.name""")
    addresses = query_all("SELECT * FROM addresses WHERE user_id=%s ORDER BY is_default DESC,id DESC", (g.user["id"],))
    product_catalog = [{
        "id": p["id"], "name": p["name"], "price": str(p["price"]),
        "unit_label": p["unit_label"], "package_type": p.get("package_type"),
        "package_quantity": p.get("package_quantity"),
        "package_measure": p.get("package_measure"),
        "category_name": p.get("category_name") or "Other"
    } for p in products]
    return render_template("user/subscriptions.html", subscriptions=rows,
                           products=products, product_catalog=product_catalog, addresses=addresses,
                           fixed_subscription_charge=SUBSCRIPTION_FIXED_CHARGE,
                           tax_rate=SUBSCRIPTION_TAX_RATE)


@app.post("/subscriptions/<int:subscription_id>/cancel")
@login_required
def cancel_subscription(subscription_id):
    if g.user["role"] == "admin":
        abort(403)
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM subscription_plans WHERE id=%s AND user_id=%s FOR UPDATE",
                        (subscription_id,g.user["id"]))
            plan = cur.fetchone()
            if not plan:
                abort(404)
            if plan["status"] in {"cancelled", "rejected", "completed"}:
                flash("This subscription is already closed.", "info")
                return redirect(url_for("subscriptions"))
            cur.execute(
                """SELECT COALESCE(SUM(actual_total),0) AS delivered_total
                   FROM subscription_deliveries WHERE subscription_id=%s AND status='delivered'""",
                (subscription_id,))
            delivered_value = _subscription_money(cur.fetchone()["delivered_total"])
            cur.execute(
                """SELECT COALESCE(SUM(amount),0) AS paid_total FROM subscription_payments
                   WHERE subscription_id=%s AND status='captured'
                     AND payment_type IN ('advance','cod_collection','adjustment')""",
                (subscription_id,))
            paid_total = _subscription_money(cur.fetchone()["paid_total"])
            refund_due = _subscription_money(max(Decimal("0.00"), paid_total-delivered_value))
            amount_due = _subscription_money(max(Decimal("0.00"), delivered_value-paid_total))
            cur.execute(
                """UPDATE subscription_plans SET status='cancelled',cancelled_at=NOW(),
                   cancellation_reason=%s,delivered_value=%s,amount_paid=%s,amount_due=%s,refund_due=%s,
                   settled_at=NOW(),updated_at=NOW() WHERE id=%s""",
                ((request.form.get("reason") or "Customer requested cancellation")[:500],
                 delivered_value,paid_total,amount_due,refund_due,subscription_id))
            cur.execute(
                """UPDATE subscription_deliveries SET status='cancelled'
                   WHERE subscription_id=%s AND status='scheduled' AND scheduled_date>CURDATE()""",
                (subscription_id,))
            cur.execute(
                """INSERT INTO subscription_changes
                   (subscription_id,actor_user_id,actor_role,change_type,effective_from,old_values,new_values,note)
                   VALUES (%s,%s,'customer','cancelled',CURDATE(),%s,%s,%s)""",
                (subscription_id,g.user["id"],json.dumps({"status":plan["status"]}),
                 json.dumps({"status":"cancelled","delivered_value":str(delivered_value),
                             "amount_paid":str(paid_total),"amount_due":str(amount_due),"refund_due":str(refund_due)}),
                 "Customer cancelled; settlement based on delivered records."))
        db.commit()
    except Exception:
        db.rollback()
        raise
    _subscription_notify(g.user["id"], "Subscription cancelled",
                         f"Subscription {plan['subscription_number']} cancelled. Balance due: Rs. {amount_due:.2f}; refund review: Rs. {refund_due:.2f}.", "/subscriptions")
    _subscription_notify_admins("Subscription cancelled", f"{plan['subscription_number']} was cancelled by customer.", "/admin/subscriptions")
    _send_subscription_email(subscription_id, f"KIYARA Dairy - Subscription {plan['subscription_number']} cancelled",
                             f"Your subscription was cancelled. Delivered value: Rs. {delivered_value:.2f}. Paid: Rs. {paid_total:.2f}. Balance due: Rs. {amount_due:.2f}. Refund due for review: Rs. {refund_due:.2f}. Any refund must be separately processed and confirmed.")
    flash(f"Subscription cancelled. Balance due Rs. {amount_due:.2f}; refund due for review Rs. {refund_due:.2f}.", "success")
    return redirect(url_for("subscriptions"))


@app.get("/admin/subscriptions")
@admin_required
def admin_subscriptions():
    rows = query_all(
        """SELECT sp.*,u.full_name AS customer_name,u.email AS customer_email
           FROM subscription_plans sp JOIN users u ON u.id=sp.user_id
           ORDER BY CASE sp.status WHEN 'pending_approval' THEN 0 WHEN 'pending_payment' THEN 1 ELSE 2 END,
                    sp.created_at DESC""")
    return render_template("admin/subscriptions.html", subscriptions=rows)


@app.get("/admin/subscriptions/<int:subscription_id>")
@admin_required
def admin_subscription_detail(subscription_id):
    plan = query_one(
        """SELECT sp.*,u.full_name AS customer_name,u.email AS customer_email
           FROM subscription_plans sp JOIN users u ON u.id=sp.user_id WHERE sp.id=%s""",
        (subscription_id,))
    if not plan:
        abort(404)
    items = _subscription_plan_items(subscription_id)
    deliveries = query_all(
        """SELECT * FROM subscription_deliveries WHERE subscription_id=%s ORDER BY scheduled_date,id""",
        (subscription_id,))
    for delivery in deliveries:
        delivery["items"] = query_all(
            """SELECT * FROM subscription_delivery_items WHERE delivery_id=%s ORDER BY id""",
            (delivery["id"],))
    return render_template("admin/subscription_detail.html", plan=plan, items=items, deliveries=deliveries)


@app.post("/admin/subscriptions/<int:subscription_id>/approve")
@admin_required
def admin_approve_subscription(subscription_id):
    plan = query_one("SELECT * FROM subscription_plans WHERE id=%s", (subscription_id,))
    if not plan:
        abort(404)
    if plan["status"] != "pending_approval":
        flash("Only pending subscriptions can be approved.", "warning")
        return redirect(url_for("admin_subscription_detail", subscription_id=subscription_id))
    if plan["payment_method"] == "razorpay":
        if not (RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET):
            flash("Razorpay is not configured. Cannot request advance payment.", "danger")
            return redirect(url_for("admin_subscription_detail", subscription_id=subscription_id))
        try:
            gateway_order = razorpay_client.order.create({
                "amount": int(Decimal(str(plan["total_amount"])) * 100),
                "currency": "INR",
                "receipt": str(plan["subscription_number"])[:40],
                "notes": {"subscription_id": str(subscription_id), "subscription_number": plan["subscription_number"]},
            })
            db = get_db()
            with db.cursor() as cur:
                cur.execute("UPDATE subscription_plans SET status='pending_payment',approved_by=%s,approved_at=NOW(),updated_at=NOW() WHERE id=%s AND status='pending_approval'",
                            (g.user["id"],subscription_id))
                cur.execute(
                    """INSERT INTO subscription_payments
                       (subscription_id,provider,payment_type,amount,currency,status,provider_order_id)
                       VALUES (%s,'razorpay','advance',%s,'INR','created',%s)""",
                    (subscription_id,plan["total_amount"],gateway_order["id"]))
            db.commit()
        except Exception:
            get_db().rollback()
            current_app.logger.exception("Could not create subscription Razorpay order")
            flash("Could not create Razorpay payment request. Please retry.", "danger")
            return redirect(url_for("admin_subscription_detail", subscription_id=subscription_id))
        _subscription_notify(plan["user_id"], "Subscription approved - payment required",
                             f"Subscription {plan['subscription_number']} is approved. Complete the advance payment to activate it.",
                             url_for("subscription_payment", subscription_id=subscription_id))
        _send_subscription_email(subscription_id, f"KIYARA Dairy - Subscription {plan['subscription_number']} approved",
                                 "Your subscription has been approved. Please log in and complete the advance payment to activate deliveries.")
        flash("Subscription approved. Customer can now pay the full advance amount.", "success")
    else:
        execute("UPDATE subscription_plans SET status='active',payment_status='unpaid',approved_by=%s,approved_at=NOW(),updated_at=NOW() WHERE id=%s",
                (g.user["id"],subscription_id))
        _subscription_notify(plan["user_id"], "Subscription approved", f"Subscription {plan['subscription_number']} is now active. COD will be collected per delivered service.", "/subscriptions")
        _send_subscription_email(subscription_id, f"KIYARA Dairy - Subscription {plan['subscription_number']} approved",
                                 "Your subscription is approved and active. COD is collected for each successful delivery.")
        flash("Subscription approved and activated for COD deliveries.", "success")
    _subscription_notify_admins("Subscription approved", f"{plan['subscription_number']} was approved.", "/admin/subscriptions")
    return redirect(url_for("admin_subscription_detail", subscription_id=subscription_id))


@app.post("/admin/subscriptions/<int:subscription_id>/reject")
@admin_required
def admin_reject_subscription(subscription_id):
    plan = query_one("SELECT * FROM subscription_plans WHERE id=%s", (subscription_id,))
    if not plan:
        abort(404)
    if plan["status"] != "pending_approval":
        flash("Only pending requests can be rejected.", "warning")
        return redirect(url_for("admin_subscription_detail", subscription_id=subscription_id))
    execute("UPDATE subscription_plans SET status='rejected',admin_note=%s,updated_at=NOW() WHERE id=%s",
            ((request.form.get("admin_note") or "Rejected by admin")[:500],subscription_id))
    execute("UPDATE subscription_deliveries SET status='cancelled' WHERE subscription_id=%s AND status='scheduled'", (subscription_id,))
    _subscription_notify(plan["user_id"], "Subscription request not approved", f"Your subscription {plan['subscription_number']} was not approved. Please contact KIYARA Dairy for details.", "/subscriptions")
    _send_subscription_email(subscription_id, f"KIYARA Dairy - Subscription {plan['subscription_number']} update",
                             "Your subscription request was not approved. Please contact KIYARA Dairy if you need assistance.")
    flash("Subscription request rejected.", "success")
    return redirect(url_for("admin_subscription_detail", subscription_id=subscription_id))


@app.post("/admin/subscription-deliveries/<int:delivery_id>/update")
@admin_required
def admin_update_subscription_delivery(delivery_id):
    delivery = query_one(
        """SELECT d.*,sp.user_id,sp.id AS subscription_id,sp.subscription_number,sp.payment_method
           FROM subscription_deliveries d JOIN subscription_plans sp ON sp.id=d.subscription_id
           WHERE d.id=%s""", (delivery_id,))
    if not delivery:
        abort(404)
    plan_state = query_one("SELECT status FROM subscription_plans WHERE id=%s", (delivery["subscription_id"],))
    if not plan_state or plan_state["status"] != "active":
        flash("Only active subscriptions can have delivery updates.", "warning")
        return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))
    new_status = (request.form.get("status") or "").strip()
    allowed = {"processing", "out_for_delivery", "delivered", "skipped", "failed"}
    if new_status not in allowed:
        flash("Invalid delivery status.", "danger")
        return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT * FROM subscription_delivery_items WHERE delivery_id=%s FOR UPDATE", (delivery_id,))
            lines = cur.fetchall()
            total = Decimal("0.00")
            for line in lines:
                raw_actual = request.form.get(f"actual_quantity_{line['id']}", str(line["planned_quantity"]))
                actual = Decimal(str(raw_actual))
                if not actual.is_finite() or actual < 0 or actual > Decimal(str(line["planned_quantity"])):
                    raise ValueError("Actual delivered quantity must be between zero and planned quantity.")
                line_total = _subscription_money(actual * Decimal(str(line["unit_price"])) / Decimal(str(line["planned_quantity"]))) if Decimal(str(line["planned_quantity"])) else Decimal("0.00")
                item_status = "delivered" if new_status == "delivered" and actual > 0 else ("skipped" if new_status in {"skipped", "failed"} or actual == 0 else "pending")
                cur.execute("UPDATE subscription_delivery_items SET actual_quantity=%s,line_total=%s,item_status=%s,delivery_note=%s WHERE id=%s",
                            (actual,line_total,item_status,(request.form.get("delivery_note") or "")[:500],line["id"]))
                if item_status == "delivered":
                    total += line_total
            if new_status == "delivered":
                if total <= 0:
                    raise ValueError("At least one product quantity must be marked as delivered.")
                fixed = Decimal(str(delivery["fixed_subscription_charge"]))
                total = _subscription_money(total + fixed)
                collection_status = "pending" if delivery["payment_method"] == "cod" else "not_applicable"
                cur.execute("UPDATE subscription_deliveries SET status='delivered',actual_total=%s,cod_collection_status=%s,delivered_at=NOW(),delivery_note=%s WHERE id=%s",
                            (total,collection_status,(request.form.get("delivery_note") or "")[:500],delivery_id))
            else:
                # If the first scheduled service is skipped/failed, move the one-time fee
                # to the next still-scheduled delivery so it is charged only once.
                skipped_fixed = Decimal(str(delivery["fixed_subscription_charge"]))
                cur.execute("UPDATE subscription_deliveries SET status=%s,actual_total=0,fixed_subscription_charge=0,delivery_note=%s WHERE id=%s",
                            (new_status,(request.form.get("delivery_note") or "")[:500],delivery_id))
                if skipped_fixed > 0:
                    cur.execute("""SELECT id FROM subscription_deliveries
                                   WHERE subscription_id=%s AND status='scheduled' AND scheduled_date>%s
                                   ORDER BY scheduled_date LIMIT 1 FOR UPDATE""",
                                (delivery["subscription_id"],delivery["scheduled_date"]))
                    next_delivery = cur.fetchone()
                    if next_delivery:
                        cur.execute("UPDATE subscription_deliveries SET fixed_subscription_charge=%s WHERE id=%s",
                                    (skipped_fixed,next_delivery["id"]))
            cur.execute("UPDATE subscription_plans SET delivered_value=(SELECT COALESCE(SUM(actual_total),0) FROM subscription_deliveries WHERE subscription_id=%s AND status='delivered'),amount_due=GREATEST(0,(SELECT COALESCE(SUM(actual_total),0) FROM subscription_deliveries WHERE subscription_id=%s AND status='delivered')-amount_paid),updated_at=NOW() WHERE id=%s",
                        (delivery["subscription_id"],delivery["subscription_id"],delivery["subscription_id"]))
        db.commit()
    except (ValueError, InvalidOperation) as exc:
        db.rollback()
        flash(str(exc), "danger")
        return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))
    except Exception:
        db.rollback()
        current_app.logger.exception("Subscription delivery update failed")
        flash("Delivery update failed.", "danger")
        return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))
    _subscription_notify(delivery["user_id"], "Subscription delivery updated",
                         f"Delivery for {delivery['scheduled_date']} is marked {new_status.replace('_',' ')}.", "/subscriptions")
    _subscription_notify_admins("Subscription delivery updated", f"{delivery['subscription_number']} delivery updated: {new_status}.", "/admin/subscriptions")
    flash("Delivery record updated.", "success")
    return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))


@app.post("/admin/subscription-deliveries/<int:delivery_id>/collect-cod")
@admin_required
def admin_collect_subscription_cod(delivery_id):
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("""SELECT d.*,sp.user_id,sp.id AS subscription_id,sp.subscription_number
                           FROM subscription_deliveries d JOIN subscription_plans sp ON sp.id=d.subscription_id
                           WHERE d.id=%s FOR UPDATE""", (delivery_id,))
            delivery = cur.fetchone()
            if not delivery:
                abort(404)
            if delivery["status"] != "delivered" or delivery["cod_collection_status"] != "pending":
                raise ValueError("Only delivered COD services awaiting collection can be collected.")
            amount = _subscription_money(delivery["actual_total"])
            cur.execute("""INSERT INTO subscription_payments
                           (subscription_id,delivery_id,provider,payment_type,amount,currency,status,paid_at)
                           VALUES (%s,%s,'cod','cod_collection',%s,'INR','captured',NOW())""",
                        (delivery["subscription_id"],delivery_id,amount))
            cur.execute("UPDATE subscription_deliveries SET cod_collection_status='collected',collected_at=NOW() WHERE id=%s", (delivery_id,))
            cur.execute("""UPDATE subscription_plans SET
                           amount_paid=(SELECT COALESCE(SUM(amount),0) FROM subscription_payments WHERE subscription_id=%s AND status='captured' AND payment_type IN ('advance','cod_collection','adjustment')),
                           amount_due=GREATEST(0,delivered_value-(SELECT COALESCE(SUM(amount),0) FROM subscription_payments WHERE subscription_id=%s AND status='captured' AND payment_type IN ('advance','cod_collection','adjustment'))),
                           updated_at=NOW() WHERE id=%s""",
                        (delivery["subscription_id"],delivery["subscription_id"],delivery["subscription_id"]))
        db.commit()
    except ValueError as exc:
        db.rollback(); flash(str(exc), "danger")
        return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))
    except Exception:
        db.rollback(); current_app.logger.exception("COD collection update failed")
        flash("COD collection could not be recorded.", "danger")
        return redirect(url_for("admin_subscriptions"))
    _subscription_notify(delivery["user_id"], "COD payment recorded", f"Rs. {amount:.2f} received for delivery {delivery['scheduled_date']}.", "/subscriptions")
    flash(f"COD collection of Rs. {amount:.2f} recorded.", "success")
    return redirect(url_for("admin_subscription_detail", subscription_id=delivery["subscription_id"]))


@app.get("/subscriptions/<int:subscription_id>/payment")
@login_required
def subscription_payment(subscription_id):
    if g.user["role"] == "admin":
        abort(403)
    plan = query_one("""SELECT sp.*,p.provider_order_id FROM subscription_plans sp
                       LEFT JOIN subscription_payments p ON p.subscription_id=sp.id AND p.provider='razorpay' AND p.payment_type='advance'
                       WHERE sp.id=%s AND sp.user_id=%s ORDER BY p.id DESC LIMIT 1""",
                     (subscription_id,g.user["id"]))
    if not plan:
        abort(404)
    if plan["status"] == "active":
        flash("Subscription is already active.", "info")
        return redirect(url_for("subscriptions"))
    if plan["status"] != "pending_payment" or not plan.get("provider_order_id"):
        flash("Payment is not available for this subscription yet.", "warning")
        return redirect(url_for("subscriptions"))
    return render_template("user/subscription_payment.html", plan=plan, razorpay_key_id=RAZORPAY_KEY_ID)


@app.post("/subscriptions/<int:subscription_id>/payment/verify")
@login_required
def subscription_payment_verify(subscription_id):
    if g.user["role"] == "admin":
        abort(403)
    payment_id = (request.form.get("razorpay_payment_id") or "").strip()
    submitted_order_id = (request.form.get("razorpay_order_id") or "").strip()
    signature = (request.form.get("razorpay_signature") or "").strip()
    record = query_one("""SELECT sp.*,p.id AS payment_record_id,p.provider_order_id,p.amount,p.currency,p.status AS payment_record_status
                         FROM subscription_plans sp JOIN subscription_payments p ON p.subscription_id=sp.id
                         WHERE sp.id=%s AND sp.user_id=%s AND p.provider='razorpay' AND p.payment_type='advance'
                         ORDER BY p.id DESC LIMIT 1""", (subscription_id,g.user["id"]))
    if not record:
        abort(404)
    if record["payment_record_status"] == "captured":
        flash("Subscription payment is already verified.", "info")
        return redirect(url_for("subscriptions"))
    expected_paise = int(Decimal(str(record["amount"])) * 100)
    try:
        if not payment_id or submitted_order_id != record["provider_order_id"]:
            raise ValueError("Payment order details do not match.")
        razorpay_client.utility.verify_payment_signature({"razorpay_order_id":record["provider_order_id"],
                                                          "razorpay_payment_id":payment_id,
                                                          "razorpay_signature":signature})
        gateway_payment = razorpay_client.payment.fetch(payment_id)
        if gateway_payment.get("order_id") != record["provider_order_id"] or int(gateway_payment.get("amount",0)) != expected_paise or gateway_payment.get("currency") != "INR":
            raise ValueError("Gateway amount or currency did not match.")
        if gateway_payment.get("status") == "authorized":
            razorpay_client.payment.capture(payment_id, expected_paise)
            gateway_payment = razorpay_client.payment.fetch(payment_id)
        if gateway_payment.get("status") != "captured":
            raise ValueError("Payment has not been captured by Razorpay yet.")
    except Exception:
        current_app.logger.exception("Subscription Razorpay verification failed: %s", subscription_id)
        flash("Payment could not be verified. Please contact KIYARA support before retrying.", "danger")
        return redirect(url_for("subscription_payment", subscription_id=subscription_id))
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT id,status FROM subscription_plans WHERE id=%s AND user_id=%s FOR UPDATE", (subscription_id,g.user["id"]))
            locked = cur.fetchone()
            if not locked:
                abort(404)
            cur.execute("""UPDATE subscription_payments SET provider_payment_id=%s,provider_signature=%s,
                           status='captured',paid_at=NOW(),raw_response=%s WHERE id=%s AND status<>'captured'""",
                        (payment_id,signature,json.dumps(dict(gateway_payment),default=str),record["payment_record_id"]))
            cur.execute("UPDATE subscription_plans SET status='active',payment_status='paid',amount_paid=%s,amount_due=0,updated_at=NOW() WHERE id=%s AND status='pending_payment'",
                        (record["total_amount"],subscription_id))
        db.commit()
    except Exception:
        db.rollback(); current_app.logger.exception("Could not save subscription payment")
        flash("Payment was captured but activation needs support review. Please contact KIYARA.", "danger")
        return redirect(url_for("subscriptions"))
    _subscription_notify(g.user["id"], "Subscription activated", f"Advance payment received. Subscription {record['subscription_number']} is now active.", "/subscriptions")
    _subscription_notify_admins("Subscription payment received", f"Advance payment received for {record['subscription_number']}.", "/admin/subscriptions")
    _send_subscription_email(subscription_id, f"KIYARA Dairy - Subscription {record['subscription_number']} activated",
                             "Your advance payment was verified and your subscription is now active. Please find your subscription invoice attached.")
    flash("Payment successful. Your subscription is now active.", "success")
    return redirect(url_for("subscriptions"))

# ============================================================
# WISHLIST PAGE
# ============================================================

@app.get("/wishlist")
@login_required
def wishlist():

    wishlist_id = get_or_create_wishlist(
        g.user["id"]
    )

    items = query_all(
        """
        SELECT p.*, c.name AS category_name
        FROM wishlist_items wi
        JOIN products p ON p.id=wi.product_id
        LEFT JOIN categories c ON c.id=p.category_id
        WHERE wi.wishlist_id=%s
        AND p.is_active=1
        ORDER BY wi.created_at DESC
        """,
        (wishlist_id,)
    )

    _attach_special_offer_badges(items)

    _attach_special_offer_badges(items)

    return render_template(
        "user/wishlist.html",
        products=items
    )


# ============================================================
# TOGGLE WISHLIST
# ============================================================

@app.post("/wishlist/toggle/<int:product_id>")
@login_required
def toggle_wishlist(product_id):

    product = query_one(
        """
        SELECT id
        FROM products
        WHERE id=%s AND is_active=1
        """,
        (product_id,)
    )

    if not product:
        abort(404)

    wishlist_id = get_or_create_wishlist(
        g.user["id"]
    )

    existing = query_one(
        """
        SELECT id
        FROM wishlist_items
        WHERE wishlist_id=%s AND product_id=%s
        """,
        (wishlist_id, product_id)
    )

    if existing:
        execute(
            "DELETE FROM wishlist_items WHERE id=%s",
            (existing["id"],)
        )

        flash(
            "Removed from wishlist.",
            "success"
        )

    else:
        execute(
            """
            INSERT INTO wishlist_items
                (wishlist_id, product_id)
            VALUES (%s, %s)
            """,
            (wishlist_id, product_id)
        )

        flash(
            "Added to wishlist.",
            "success"
        )

    return redirect(
        request.referrer or url_for("products")
    )


# ============================================================
# CUSTOMER PROFILE
# ============================================================
@app.route("/profile", methods=["GET", "POST"])
@login_required
def profile():

    user_id = g.user["id"]

    if g.user["role"] != "customer":
        return redirect(url_for("admin_dashboard"))

    if request.method == "POST":

        name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip() or None
        dob_text = request.form.get("date_of_birth", "").strip()
        village = request.form.get("village", "").strip() or None
        mandal = request.form.get("mandal", "").strip() or None

        address_id_text = request.form.get("address_id", "").strip()
        recipient_name = request.form.get("recipient_name", "").strip()
        address_phone = request.form.get("address_phone", "").strip()
        line1 = request.form.get("address_line1", "").strip()
        line2 = request.form.get("address_line2", "").strip()
        landmark = request.form.get("landmark", "").strip()
        city = request.form.get("city", "").strip()
        district = request.form.get("district", "").strip()
        state = request.form.get("state", "").strip()
        postal_code = request.form.get("postal_code", "").strip()
        country = request.form.get("country", "India").strip() or "India"
        address_type = request.form.get("address_type", "home").strip()
        make_default = request.form.get("is_default") == "1"

        # Validate personal details.
        if not name:
            flash("Full name is required.", "danger")
            return redirect(url_for("profile"))

        if len(name) > 120:
            flash("Name must not exceed 120 characters.", "danger")
            return redirect(url_for("profile"))

        if phone:
            normalized_phone = re.sub(r"[\s-]", "", phone)

            if not re.fullmatch(r"\+?[0-9]{10,15}", normalized_phone):
                flash("Enter a valid phone number.", "danger")
                return redirect(url_for("profile"))

            phone = normalized_phone

        # Validate date of birth.
        dob = None

        if dob_text:
            try:
                dob = datetime.strptime(dob_text, "%Y-%m-%d").date()

                if dob > datetime.now().date():
                    flash("Date of birth cannot be in the future.", "danger")
                    return redirect(url_for("profile"))

            except ValueError:
                flash("Enter a valid date of birth.", "danger")
                return redirect(url_for("profile"))

        # Detect whether the customer submitted address details.
        address_values = [
            recipient_name,
            address_phone,
            line1,
            line2,
            landmark,
            city,
            district,
            state,
            postal_code
        ]

        has_address = any(address_values)

        if has_address:

            if not all([
                recipient_name,
                address_phone,
                line1,
                city,
                state,
                postal_code
            ]):
                flash(
                    "Please complete recipient name, address, city, state and PIN code.",
                    "danger"
                )
                return redirect(url_for("profile"))

            if len(recipient_name) > 120 or len(address_phone) > 20:
                flash("Please check recipient name and phone number.", "danger")
                return redirect(url_for("profile"))

            if len(line1) > 255 or len(line2) > 255:
                flash("Address lines are too long.", "danger")
                return redirect(url_for("profile"))

            if len(landmark) > 150 or len(city) > 100:
                flash("Please check landmark and city details.", "danger")
                return redirect(url_for("profile"))

            if len(district) > 100 or len(state) > 100:
                flash("Please check district and state details.", "danger")
                return redirect(url_for("profile"))

            if not re.fullmatch(r"[1-9][0-9]{5}", postal_code):
                flash("Enter a valid 6-digit Indian PIN code.", "danger")
                return redirect(url_for("profile"))

            if address_type not in ("home", "work", "other"):
                flash("Select a valid address type.", "danger")
                return redirect(url_for("profile"))

            if not re.fullmatch(r"\+?[0-9\s-]{10,20}", address_phone):
                flash("Enter a valid delivery phone number.", "danger")
                return redirect(url_for("profile"))

        address_id = None

        if address_id_text:
            try:
                address_id = int(address_id_text)
                if address_id <= 0:
                    raise ValueError
            except ValueError:
                flash("Invalid address selection.", "danger")
                return redirect(url_for("profile"))

        # Preserve the existing profile image unless a new image is uploaded.
        image_url = g.user.get("profile_image_url")
        upload = request.files.get("profile_image")

        if upload and upload.filename:
            try:
                image_url = save_image(upload, "profiles")
            except Exception as exc:
                flash(str(exc), "danger")
                return redirect(url_for("profile"))

        db = get_db()

        try:
            with db.cursor() as cur:

                # Lock the customer row before handling DOB.
                cur.execute(
                    """
                    SELECT date_of_birth
                    FROM users
                    WHERE id=%s
                    FOR UPDATE
                    """,
                    (user_id,)
                )
                locked_user = cur.fetchone()

                if not locked_user:
                    raise ValueError("Customer account was not found.")

                # DOB can be saved only once. Existing DOB is permanent.
                if locked_user["date_of_birth"] is None and dob is not None:
                    cur.execute(
                        """
                        UPDATE users
                        SET date_of_birth=%s
                        WHERE id=%s AND date_of_birth IS NULL
                        """,
                        (dob, user_id)
                    )

                # Update personal details without overwriting DOB.
                cur.execute(
                    """
                    UPDATE users
                    SET
                        full_name=%s,
                        phone=%s,
                        village=%s,
                        mandal=%s,
                        profile_image_url=%s
                    WHERE id=%s
                    """,
                    (
                        name,
                        phone,
                        village,
                        mandal,
                        image_url,
                        user_id
                    )
                )

                if has_address:

                    # Verify that the selected address belongs to this user.
                    if address_id:
                        cur.execute(
                            """
                            SELECT id, is_default
                            FROM addresses
                            WHERE id=%s AND user_id=%s
                            FOR UPDATE
                            """,
                            (address_id, user_id)
                        )

                        existing_address = cur.fetchone()

                        if not existing_address:
                            raise ValueError(
                                "Selected address does not belong to your account."
                            )

                    else:
                        existing_address = None

                    # New addresses become default when no address exists.
                    if existing_address:
                        should_be_default = (
                            1 if make_default
                            else existing_address["is_default"]
                        )
                    else:
                        cur.execute(
                            """
                            SELECT COUNT(*) AS total
                            FROM addresses
                            WHERE user_id=%s
                            """,
                            (user_id,)
                        )

                        address_count = cur.fetchone()["total"]

                        should_be_default = (
                            1 if make_default or address_count == 0 else 0
                        )

                    # Set only this customer's selected default address.
                    if should_be_default:
                        cur.execute(
                            """
                            UPDATE addresses
                            SET is_default=0
                            WHERE user_id=%s
                            """,
                            (user_id,)
                        )

                    if existing_address:

                        cur.execute(
                            """
                            UPDATE addresses
                            SET
                                recipient_name=%s,
                                phone=%s,
                                address_line1=%s,
                                address_line2=%s,
                                landmark=%s,
                                city=%s,
                                district=%s,
                                state=%s,
                                postal_code=%s,
                                country=%s,
                                address_type=%s,
                                is_default=%s
                            WHERE id=%s AND user_id=%s
                            """,
                            (
                                recipient_name,
                                address_phone,
                                line1,
                                line2 or None,
                                landmark or None,
                                city,
                                district or None,
                                state,
                                postal_code,
                                country,
                                address_type,
                                should_be_default,
                                address_id,
                                user_id
                            )
                        )

                    else:

                        cur.execute(
                            """
                            INSERT INTO addresses (
                                user_id,
                                recipient_name,
                                phone,
                                address_line1,
                                address_line2,
                                landmark,
                                city,
                                district,
                                state,
                                postal_code,
                                country,
                                address_type,
                                is_default
                            )
                            VALUES (
                                %s,%s,%s,%s,%s,%s,%s,
                                %s,%s,%s,%s,%s,%s
                            )
                            """,
                            (
                                user_id,
                                recipient_name,
                                address_phone,
                                line1,
                                line2 or None,
                                landmark or None,
                                city,
                                district or None,
                                state,
                                postal_code,
                                country,
                                address_type,
                                should_be_default
                            )
                        )

            db.commit()

            flash("Your profile has been updated successfully.", "success")
            return redirect(url_for("profile"))

        except ValueError as exc:
            db.rollback()
            flash(str(exc), "danger")

        except pymysql.err.IntegrityError:
            db.rollback()
            flash(
                "This phone number is already registered with another account.",
                "danger"
            )

        except Exception:
            db.rollback()
            app.logger.exception("Customer profile update failed.")
            flash(
                "Unable to update your profile. Please try again.",
                "danger"
            )

    fresh_user = query_one(
        "SELECT * FROM users WHERE id=%s",
        (user_id,)
    )

    addresses = query_all(
        """
        SELECT *
        FROM addresses
        WHERE user_id=%s
        ORDER BY is_default DESC, id DESC
        """,
        (user_id,)
    )

    selected_address = next(
        (a for a in addresses if a["is_default"]),
        addresses[0] if addresses else None
    )

    return render_template(
        "user/profile.html",
        profile_user=fresh_user,
        addresses=addresses,
        selected_address=selected_address
    )
# ============================================================


# ============================================================
# CUSTOMER WEBSITE EXPERIENCE REVIEWS
# ============================================================

@app.route("/my-website-review", methods=["GET", "POST"])
@login_required
def my_website_review():
    """View or submit the logged-in customer's website experience review."""

    if g.user.get("role") != "customer":
        return redirect(url_for("admin_dashboard"))

    user_id = g.user["id"]

    # Close the global review invitation after opening this page.
    session.pop("website_review_prompt", None)

    try:
        eligibility = _get_website_review_login_status(user_id) or {}
        has_active_customer = bool(
            eligibility.get("has_active_customer")
        )
        if not has_active_customer:
            abort(403)

        active_review = query_one(
            """
            SELECT id, rating, review_text, sentiment, created_at
            FROM website_experience_reviews
            WHERE active_user_id=%s AND is_deleted=0
            LIMIT 1
            """,
            (user_id,)
        )

        if request.method == "POST":
            if active_review:
                flash(
                    "You already have an active website review. Delete it before submitting another.",
                    "info"
                )
                return redirect(url_for("my_website_review"))

            rating_text = request.form.get("rating", "").strip()
            review_text = request.form.get("review_text", "").strip()

            try:
                rating = int(rating_text)
            except (TypeError, ValueError):
                rating = 0

            if rating < 1 or rating > 5:
                flash("Please select a rating from 1 to 5 stars.", "danger")
                return redirect(url_for("my_website_review"))

            if len(review_text) < 10:
                flash("Please write at least 10 characters about your experience.", "danger")
                return redirect(url_for("my_website_review"))

            if len(review_text) > 2000:
                flash("Your review must not exceed 2000 characters.", "danger")
                return redirect(url_for("my_website_review"))

            sentiment = _classify_website_review_sentiment(
                review_text,
                rating
            )

            try:
                execute(
                    """
                    INSERT INTO website_experience_reviews (
                        user_id,
                        active_user_id,
                        rating,
                        review_text,
                        sentiment,
                        sentiment_source,
                        is_deleted
                    )
                    VALUES (%s, %s, %s, %s, %s, 'auto', 0)
                    """,
                    (
                        user_id,
                        user_id,
                        rating,
                        review_text,
                        sentiment
                    )
                )
            except pymysql.err.IntegrityError:
                flash(
                    "An active website review already exists for your account.",
                    "info"
                )
                return redirect(url_for("my_website_review"))

            session.pop("website_review_prompt", None)
            session.pop("website_review_prompt_dismissed", None)

            flash("Thank you! Your website experience review has been submitted.", "success")
            return redirect(url_for("my_website_review"))

        return render_template(
            "user/my_website_review.html",
            review=active_review,
            has_active_customer=has_active_customer
        )

    except Exception:
        app.logger.exception(
            "Customer website review page failed for customer #%s",
            user_id
        )
        abort(500)


@app.post("/website-review/dismiss")
@login_required
def dismiss_website_review_prompt():
    """Dismiss the website review invitation for this login session only."""
    if g.user.get("role") == "customer":
        session["website_review_prompt_dismissed"] = True

    return redirect(url_for("user_dashboard"))


@app.post("/my-website-review/delete")
@login_required
def delete_my_website_review():
    """Soft-delete only the logged-in customer's active website review."""

    if g.user.get("role") != "customer":
        return redirect(url_for("admin_dashboard"))

    user_id = g.user["id"]

    try:
        execute(
            """
            UPDATE website_experience_reviews
            SET
                is_deleted=1,
                active_user_id=NULL,
                deleted_at=NOW()
            WHERE user_id=%s
              AND active_user_id=%s
              AND is_deleted=0
            """,
            (user_id, user_id)
        )

        session.pop("website_review_prompt", None)

        flash(
            "Your website review was deleted. You can submit a new review anytime.",
            "success"
        )

    except Exception:
        app.logger.exception(
            "Customer website review deletion failed for customer #%s",
            user_id
        )
        flash("Unable to delete your review. Please try again.", "danger")

    return redirect(url_for("my_website_review"))


# CUSTOMER SETTINGS
# ============================================================

@app.get("/settings")
@login_required
def customer_settings():

    # Only customer accounts can access customer settings.
    if g.user["role"] != "customer":
        return redirect(url_for("admin_dashboard"))

    return render_template("user/settings.html")


# ============================================================
# CONTACT PAGE
# ============================================================

def _send_support_email(recipient, subject, body):
    """Send one support email using existing SMTP settings."""
    host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    port = int(os.getenv("MAIL_PORT", "587"))
    username = os.getenv("MAIL_USERNAME", "")
    password = os.getenv("MAIL_PASSWORD", "")
    sender = os.getenv("MAIL_DEFAULT_SENDER", username)
    use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1" or port == 465

    if not all([username, password, sender]):
        raise RuntimeError("Support email SMTP settings are incomplete.")

    email_message = EmailMessage()
    email_message["Subject"] = subject
    email_message["From"] = sender
    email_message["To"] = recipient
    email_message.set_content(body)

    context = ssl.create_default_context()
    if use_ssl:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as server:
            server.login(username, password)
            server.send_message(email_message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(email_message)


def _support_needs_human_review(subject, message):
    """Escalate account-specific and transactional questions."""
    text = f"{subject or ''} {message or ''}".casefold()

    if re.search(
        r"\b(order|delivery|tracking|payment|refund|return|cancel|"
        r"cancellation|subscription|account|login|password|otp|invoice|"
        r"transaction|charged)\b",
        text
    ):
        return True

    regional_terms = (
        "???????", "??????", "?????????", "??????", "?????",
        "???????", "??????", "?????", "????", "??????????",
        "?????? ?????", "????", "??????", "????", "?????",
        "????", "????", "???? ?????",
    )
    return any(term in text for term in regional_terms)


@app.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "GET":
        return render_template("contact.html")

    name = (request.form.get("name") or "").strip()
    email = (request.form.get("email") or "").strip().lower()
    # Use the authenticated customer account email for support replies.
    if g.user and g.user.get("role") == "customer":
        email = (g.user.get("email") or "").strip().lower()
    # Use the authenticated customer account email for support replies.
    if g.user and g.user.get("role") == "customer":
        email = (g.user.get("email") or "").strip().lower()
    phone = (request.form.get("phone") or "").strip()
    subject = (request.form.get("subject") or "").strip()
    message = (request.form.get("message") or "").strip()

    if not phone and g.user:
        phone = (g.user.get("phone") or "").strip()

    if (
        not name or len(name) > 120
        or not email or len(email) > 190
        or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
        or len(phone) > 20
        or len(subject) > 180
        or not message or len(message) > 1200
    ):
        flash("Please check your name, email, phone, subject and message.", "danger")
        return redirect(url_for("contact"))

    support_email = os.getenv("SUPPORT_EMAIL", "supportkiyaratonemilk@gmail.com").strip()

    # Only database write: one new support ticket in the existing table.
    # execute() commits before any AI or email operation.
    ticket_id = execute(
        """
        INSERT INTO contact_messages
            (name, email, phone, subject, message)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (name, email, phone or None, subject or None, message)
    )

    needs_review = _support_needs_human_review(subject, message)
    ai_answer = None
    review_reason = ""

    if needs_review:
        review_reason = "This question needs human review because it may involve account or transaction details."
    else:
        try:
            support_catalog = query_all("""
                SELECT p.id, p.name, p.slug, p.price, p.unit_label,
                       p.package_type, p.package_quantity, p.package_measure,
                       p.stock_quantity, p.image_url, p.short_description,
                       p.description, c.name AS category_name,
                       c.slug AS category_slug
                FROM products p
                INNER JOIN categories c ON c.id = p.category_id
                WHERE p.is_active = 1 AND c.is_active = 1
                ORDER BY p.is_featured DESC, p.name ASC
                LIMIT 500
            """)
            ai_answer = generate_support_reply(message, catalog=support_catalog)
        except Exception:
            current_app.logger.exception(
                "KIYARA support AI failed for ticket %s", ticket_id
            )
            review_reason = "Automatic AI answering was unavailable; human review is required."

    if ai_answer:
        customer_subject = f"KIYARA Support Answer - Ticket #{ticket_id}"
        customer_body = (
            f"Hello {name},\n\n"
            "Thank you for contacting KIYARA Dairy.\n\n"
            "KIYARA AI's response to your general question:\n\n"
            f"{ai_answer}\n\n"
            f"Support ticket: #{ticket_id}\n"
            "If this does not resolve your question, contact our support team.\n\n"
            "KIYARA Dairy Customer Support"
        )
        support_subject = f"New Support Ticket #{ticket_id}"
        support_body = (
            f"New KIYARA Dairy support ticket #{ticket_id}\n\n"
            f"Name: {name}\nEmail: {email}\nPhone: {phone or 'Not provided'}\n"
            f"Subject: {subject or 'Not specified'}\n\n"
            f"Customer question:\n{message}\n\n"
            f"KIYARA AI response:\n{ai_answer}\n"
        )
    else:
        customer_subject = f"KIYARA Support Received - Ticket #{ticket_id}"
        customer_body = (
            f"Hello {name},\n\n"
            "Thank you for contacting KIYARA Dairy.\n"
            "Your support request has been received and will be reviewed "
            "by our customer support team.\n\n"
            f"Ticket number: #{ticket_id}\n\n"
            "Never email us your password, OTP, card details or UPI PIN.\n\n"
            "KIYARA Dairy Customer Support"
        )
        support_subject = f"Human Review Required - Ticket #{ticket_id}"
        support_body = (
            f"KIYARA Dairy ticket #{ticket_id} requires human review.\n\n"
            f"Reason: {review_reason}\n\n"
            f"Name: {name}\nEmail: {email}\nPhone: {phone or 'Not provided'}\n"
            f"Subject: {subject or 'Not specified'}\n\n"
            f"Customer question:\n{message}\n"
        )

    support_sent = False
    customer_sent = False

    try:
        _send_support_email(support_email, support_subject, support_body)
        support_sent = True
    except Exception:
        current_app.logger.exception(
            "Support inbox email failed for ticket %s", ticket_id
        )

    try:
        _send_support_email(email, customer_subject, customer_body)
        customer_sent = True
    except Exception:
        current_app.logger.exception(
            "Customer support email failed for ticket %s", ticket_id
        )

    if support_sent and customer_sent:
        flash(
            f"Your support ticket #{ticket_id} was saved. A confirmation email has been sent.",
            "success"
        )
    else:
        flash(
            f"Your support ticket #{ticket_id} was saved. Email delivery could not be confirmed.",
            "warning"
        )

    return redirect(url_for("contact"))


# ============================================================
# DELIVERY PARTNER MANAGEMENT
# ============================================================

@app.route("/admin/delivery-partners", methods=["GET", "POST"])
@admin_required
def admin_delivery_partners():
    if request.method == "POST":
        full_name = (request.form.get("full_name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        phone = (request.form.get("phone") or "").strip()
        password = request.form.get("password") or ""

        if not full_name or len(full_name) > 120:
            flash("Enter a valid partner name (maximum 120 characters).", "danger")
            return redirect(url_for("admin_delivery_partners"))

        if (
            len(email) > 190
            or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email)
        ):
            flash("Enter a valid email address.", "danger")
            return redirect(url_for("admin_delivery_partners"))

        if not phone.isdigit() or not (10 <= len(phone) <= 15):
            flash("Phone number must contain 10 to 15 digits.", "danger")
            return redirect(url_for("admin_delivery_partners"))

        if len(password) < 12:
            flash("Partner password must be at least 12 characters.", "danger")
            return redirect(url_for("admin_delivery_partners"))

        try:
            execute(
                """
                INSERT INTO users
                    (full_name, email, phone, password_hash, role, is_active)
                VALUES (%s, %s, %s, %s, 'delivery_partner', 1)
                """,
                (
                    full_name,
                    email,
                    phone,
                    generate_password_hash(password),
                )
            )
            flash("Delivery partner account created successfully.", "success")

        except pymysql.err.IntegrityError:
            flash(
                "That email address or phone number is already registered.",
                "danger"
            )

        except Exception:
            current_app.logger.exception("Could not create delivery partner.")
            flash("Partner account could not be created. Check the application log.", "danger")

        return redirect(url_for("admin_delivery_partners"))

    partners = query_all(
        """
        SELECT id, full_name, email, phone, is_active, created_at, last_login_at
        FROM users
        WHERE role='delivery_partner'
        ORDER BY created_at DESC, id DESC
        """
    )

    return render_template(
        "admin/delivery_partners.html",
        partners=partners
    )


@app.post("/admin/delivery-partners/<int:partner_id>/status")
@admin_required
def admin_toggle_delivery_partner(partner_id):
    active_value = (request.form.get("is_active") or "").strip()

    if active_value not in {"0", "1"}:
        abort(400)

    partner = query_one(
        """
        SELECT id, full_name
        FROM users
        WHERE id=%s AND role='delivery_partner'
        """,
        (partner_id,)
    )

    if not partner:
        abort(404)

    execute(
        """
        UPDATE users
        SET is_active=%s
        WHERE id=%s AND role='delivery_partner'
        """,
        (int(active_value), partner_id)
    )

    flash(
        "Partner account activated." if active_value == "1"
        else "Partner account deactivated.",
        "success"
    )
    return redirect(url_for("admin_delivery_partners"))


# ============================================================
# DELIVERY PARTNER DASHBOARD
# ============================================================

@app.get("/delivery-partner")
@login_required
@delivery_partner_required
def delivery_partner_dashboard():
    partner_id = g.user["id"]

    deliveries = query_all(
        """
        SELECT
            bc.id,
            bc.user_id,
            bc.birthday_year,
            bc.product_name_snapshot,
            bc.gift_quantity,
            bc.status,
            bc.recipient_name,
            bc.recipient_phone,
            bc.delivery_address,
            bc.tracking_reference,
            bc.assigned_at,
            bc.picked_up_at,
            bc.out_for_delivery_at,
            bc.arrived_at,
            bc.created_at,
            u.full_name AS customer_name
        FROM birthday_gift_claims AS bc
        INNER JOIN users AS u ON u.id = bc.user_id
        WHERE bc.delivery_partner_user_id = %s
          AND bc.status IN (
              'assigned',
              'picked_up',
              'out_for_delivery',
              'arrived',
              'delivered'
          )
        ORDER BY
            CASE WHEN bc.status = 'delivered' THEN 1 ELSE 0 END,
            bc.assigned_at DESC,
            bc.id DESC
        LIMIT 100
        """,
        (partner_id,)
    )

    return render_template(
        "delivery_partner/dashboard.html",
        deliveries=deliveries
    )


@app.post("/delivery-partner/claim/update")
@login_required
@delivery_partner_required
def delivery_partner_update_claim():
    claim_raw = (request.form.get("claim_id") or "").strip()
    new_status = (request.form.get("status") or "").strip().lower()

    transitions = {
        "picked_up": ("assigned", "picked_up_at", "Picked Up"),
        "out_for_delivery": (
            "picked_up", "out_for_delivery_at", "Out for Delivery"
        ),
        "arrived": ("out_for_delivery", "arrived_at", "Arrived"),
    }

    try:
        claim_id = int(claim_raw)
        if claim_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        flash("Invalid birthday delivery.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    if new_status not in transitions:
        flash("Invalid delivery status transition.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    expected_status, timestamp_column, label = transitions[new_status]
    db = get_db()
    customer_id = None
    tracking_reference = None

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, status, tracking_reference
                FROM birthday_gift_claims
                WHERE id = %s
                  AND delivery_partner_user_id = %s
                FOR UPDATE
                """,
                (claim_id, g.user["id"])
            )
            claim = cur.fetchone()

            if not claim:
                raise ValueError(
                    "This delivery is not assigned to your account."
                )

            if claim["status"] != expected_status:
                raise ValueError(
                    "This action is not allowed for the current delivery status."
                )

            # timestamp_column is selected only from the fixed allowlist above.
            cur.execute(
                f"""
                UPDATE birthday_gift_claims
                SET status = %s,
                    {timestamp_column} = COALESCE({timestamp_column}, NOW())
                WHERE id = %s
                  AND delivery_partner_user_id = %s
                  AND status = %s
                """,
                (
                    new_status,
                    claim_id,
                    g.user["id"],
                    expected_status
                )
            )

            if cur.rowcount != 1:
                raise RuntimeError("Delivery status update failed.")

            cur.execute(
                """
                INSERT INTO birthday_gift_events
                    (claim_id, actor_user_id, event_type, description)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    claim_id,
                    g.user["id"],
                    "partner_" + new_status,
                    "Delivery partner updated the delivery status to "
                    + label + "."
                )
            )

            customer_id = claim["user_id"]
            tracking_reference = claim["tracking_reference"]

        db.commit()

    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("delivery_partner_dashboard"))

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Partner delivery update failed for claim %s",
            claim_id
        )
        flash("Could not update this delivery. Please try again.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    try:
        _subscription_notify(
            customer_id,
            "Birthday gift delivery update",
            (
                "Your birthday gift delivery status is now "
                + label + "."
                + (
                    " Reference: " + tracking_reference
                    if tracking_reference else ""
                )
            ),
            url_for("customer_birthday_gift", claim_id=claim_id)
        )
    except Exception:
        current_app.logger.exception(
            "Customer delivery notification failed for claim %s",
            claim_id
        )

    flash(
        "Delivery #" + str(claim_id) + " updated: " + label + ".",
        "success"
    )
    return redirect(url_for("delivery_partner_dashboard"))




# ============================================================
# BIRTHDAY DELIVERY HANDOVER OTP
# ============================================================

def _birthday_delivery_otp_digest(claim_id, partner_id, otp):
    """HMAC digest bound to one claim and one delivery partner."""
    payload = (
        f"birthday-delivery:{claim_id}:{partner_id}:{otp}"
    ).encode("utf-8")

    secret = app.config["SECRET_KEY"].encode("utf-8")

    return hmac.new(
        secret,
        payload,
        hashlib.sha256
    ).hexdigest()


def _send_birthday_handover_otp_email(
    email, customer_name, otp, claim_id, tracking_reference
):
    """Email a delivery handover OTP to the customer."""

    host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    port = int(os.getenv("MAIL_PORT", "587"))
    username = os.getenv("MAIL_USERNAME", "")
    password = os.getenv("MAIL_PASSWORD", "")
    sender = os.getenv("MAIL_DEFAULT_SENDER", username)
    use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1"

    if not all([email, username, password, sender]):
        raise RuntimeError("Birthday handover email configuration is missing.")

    message = EmailMessage()
    message["Subject"] = "KIYARA Dairy - Birthday Gift Delivery OTP"
    message["From"] = sender
    message["To"] = email

    message.set_content(
        f"Dear {customer_name or 'Customer'},\n\n"
        "Your KIYARA birthday gift has reached your delivery address.\n\n"
        f"Your delivery handover OTP is: {otp}\n\n"
        "Share this code only with the delivery partner when you "
        "physically receive your gift.\n"
        "This code expires in 10 minutes and can be used only once.\n"
        "KIYARA staff will never ask you to share this code by phone.\n\n"
        f"Delivery Reference: {tracking_reference or claim_id}\n"
        f"Claim ID: {claim_id}\n\n"
        "Thank you,\nTeam KIYARA Dairy"
    )

    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(
            host, port, context=context, timeout=20
        ) as server:
            server.login(username, password)
            server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(message)

    return True


@app.post("/delivery-partner/claim/request-handover-otp")
@login_required
@delivery_partner_required
def delivery_partner_request_handover_otp():
    """Generate and email a one-time handover OTP to the customer."""

    try:
        claim_id = int(request.form.get("claim_id", ""))
        if claim_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        flash("Invalid birthday delivery.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    db = get_db()
    otp_id = None
    otp = None
    customer_email = None
    customer_name = None
    tracking_reference = None

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT
                    bc.id,
                    bc.user_id,
                    bc.status,
                    bc.tracking_reference,
                    u.email,
                    u.full_name
                FROM birthday_gift_claims AS bc
                INNER JOIN users AS u ON u.id = bc.user_id
                WHERE bc.id = %s
                  AND bc.delivery_partner_user_id = %s
                  AND u.is_active = 1
                FOR UPDATE
                """,
                (claim_id, g.user["id"])
            )
            claim = cur.fetchone()

            if not claim:
                raise ValueError(
                    "This delivery is not assigned to your account."
                )

            if claim["status"] != "arrived":
                raise ValueError(
                    "Handover OTP is available only after marking Arrived."
                )

            if not claim.get("email"):
                raise ValueError("Customer email address is unavailable.")

            # Prevent repeated OTP emails within 60 seconds.
            cur.execute(
                """
                SELECT created_at
                FROM birthday_delivery_otps
                WHERE claim_id = %s
                  AND partner_user_id = %s
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (claim_id, g.user["id"])
            )
            previous = cur.fetchone()

            if previous:
                cur.execute(
                    """
                    SELECT
                        TIMESTAMPDIFF(SECOND, created_at, NOW()) AS age_seconds
                    FROM birthday_delivery_otps
                    WHERE claim_id = %s
                      AND partner_user_id = %s
                    ORDER BY id DESC
                    LIMIT 1
                    """,
                    (claim_id, g.user["id"])
                )
                age = cur.fetchone()

                if age and age["age_seconds"] < 60:
                    raise ValueError(
                        "Please wait 60 seconds before requesting another OTP."
                    )

            # Invalidate all older, unused codes for this assignment.
            cur.execute(
                """
                UPDATE birthday_delivery_otps
                SET invalidated_at = NOW()
                WHERE claim_id = %s
                  AND partner_user_id = %s
                  AND verified_at IS NULL
                  AND invalidated_at IS NULL
                """,
                (claim_id, g.user["id"])
            )

            otp = f"{secrets.randbelow(1000000):06d}"
            digest = _birthday_delivery_otp_digest(
                claim_id, g.user["id"], otp
            )

            cur.execute(
                """
                INSERT INTO birthday_delivery_otps
                    (claim_id, partner_user_id, otp_hash, expires_at)
                VALUES (%s, %s, %s, DATE_ADD(NOW(), INTERVAL 10 MINUTE))
                """,
                (claim_id, g.user["id"], digest)
            )

            otp_id = cur.lastrowid
            customer_email = claim["email"]
            customer_name = claim["full_name"]
            tracking_reference = claim["tracking_reference"]

        db.commit()

    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("delivery_partner_dashboard"))

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Could not create handover OTP for claim %s", claim_id
        )
        flash("Could not create the handover OTP. Please try again.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    # Send only after the OTP row has been committed.
    try:
        _send_birthday_handover_otp_email(
            customer_email,
            customer_name,
            otp,
            claim_id,
            tracking_reference
        )
    except Exception:
        current_app.logger.exception(
            "Handover OTP email failed for claim %s", claim_id
        )
        try:
            execute(
                """
                UPDATE birthday_delivery_otps
                SET invalidated_at = NOW()
                WHERE id = %s
                  AND verified_at IS NULL
                """,
                (otp_id,)
            )
        except Exception:
            current_app.logger.exception(
                "Could not invalidate undelivered OTP for claim %s",
                claim_id
            )

        flash(
            "OTP email could not be sent. The generated code has been invalidated.",
            "danger"
        )
        return redirect(url_for("delivery_partner_dashboard"))

    try:
        execute(
            """
            INSERT INTO birthday_gift_events
                (claim_id, actor_user_id, event_type, description)
            VALUES (%s, %s, %s, %s)
            """,
            (
                claim_id,
                g.user["id"],
                "handover_otp_sent",
                "Delivery handover OTP email sent to the customer."
            )
        )
        _subscription_notify(
            claim_id and query_one(
                "SELECT user_id FROM birthday_gift_claims WHERE id=%s",
                (claim_id,)
            )["user_id"],
            "Birthday gift handover OTP sent",
            "A delivery handover OTP has been sent to your registered email.",
            url_for("customer_birthday_gift", claim_id=claim_id)
        )
    except Exception:
        current_app.logger.exception(
            "Handover OTP audit/notification failed for claim %s", claim_id
        )

    flash(
        "Handover OTP sent to the customer's registered email. "
        "Ask the customer to read the code to you at handover.",
        "success"
    )
    return redirect(url_for("delivery_partner_dashboard"))


@app.post("/delivery-partner/claim/verify-handover-otp")
@login_required
@delivery_partner_required
def delivery_partner_verify_handover_otp():
    """Verify customer handover OTP and complete the delivery."""

    try:
        claim_id = int(request.form.get("claim_id", ""))
        if claim_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        flash("Invalid birthday delivery.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    otp = (request.form.get("otp") or "").strip()
    if not re.fullmatch(r"\d{6}", otp):
        flash("Enter the six-digit customer handover OTP.", "warning")
        return redirect(url_for("delivery_partner_dashboard"))

    db = get_db()
    customer = None

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT
                    bc.id,
                    bc.user_id,
                    bc.status,
                    bc.tracking_reference,
                    bc.product_name_snapshot,
                    bc.delivery_person_name,
                    u.email,
                    u.full_name
                FROM birthday_gift_claims AS bc
                INNER JOIN users AS u ON u.id = bc.user_id
                WHERE bc.id = %s
                  AND bc.delivery_partner_user_id = %s
                FOR UPDATE
                """,
                (claim_id, g.user["id"])
            )
            claim = cur.fetchone()

            if not claim:
                raise ValueError(
                    "This delivery is not assigned to your account."
                )

            if claim["status"] != "arrived":
                raise ValueError(
                    "This delivery is not awaiting handover verification."
                )

            cur.execute(
                """
                SELECT id, otp_hash, expires_at, attempts
                FROM birthday_delivery_otps
                WHERE claim_id = %s
                  AND partner_user_id = %s
                  AND verified_at IS NULL
                  AND invalidated_at IS NULL
                ORDER BY id DESC
                LIMIT 1
                FOR UPDATE
                """,
                (claim_id, g.user["id"])
            )
            otp_row = cur.fetchone()

            if not otp_row:
                raise ValueError(
                    "No active handover OTP. Request a new OTP first."
                )

            cur.execute(
                "SELECT NOW() AS server_now"
            )
            server_time = cur.fetchone()["server_now"]

            if otp_row["expires_at"] <= server_time:
                cur.execute(
                    """
                    UPDATE birthday_delivery_otps
                    SET invalidated_at = NOW()
                    WHERE id = %s
                    """,
                    (otp_row["id"],)
                )
                db.commit()
                raise ValueError(
                    "Handover OTP expired. Request a new OTP."
                )

            if otp_row["attempts"] >= 5:
                cur.execute(
                    """
                    UPDATE birthday_delivery_otps
                    SET invalidated_at = NOW()
                    WHERE id = %s
                    """,
                    (otp_row["id"],)
                )
                db.commit()
                raise ValueError(
                    "OTP attempt limit reached. Request a new OTP."
                )

            expected_digest = _birthday_delivery_otp_digest(
                claim_id, g.user["id"], otp
            )

            if not hmac.compare_digest(
                otp_row["otp_hash"], expected_digest
            ):
                new_attempts = otp_row["attempts"] + 1
                cur.execute(
                    """
                    UPDATE birthday_delivery_otps
                    SET attempts = %s,
                        invalidated_at = CASE
                            WHEN %s >= 5 THEN NOW()
                            ELSE invalidated_at
                        END
                    WHERE id = %s
                    """,
                    (new_attempts, new_attempts, otp_row["id"])
                )
                db.commit()

                if new_attempts >= 5:
                    raise ValueError(
                        "Incorrect OTP. Attempt limit reached; request a new OTP."
                    )

                raise ValueError(
                    f"Incorrect OTP. {5 - new_attempts} attempts remaining."
                )

            cur.execute(
                """
                UPDATE birthday_delivery_otps
                SET verified_at = NOW()
                WHERE id = %s
                  AND verified_at IS NULL
                  AND invalidated_at IS NULL
                """,
                (otp_row["id"],)
            )

            if cur.rowcount != 1:
                raise RuntimeError("OTP verification could not be completed.")

            cur.execute(
                """
                UPDATE birthday_gift_claims
                SET status = 'delivered',
                    delivered_at = NOW(),
                    delivery_handover_verified_at = NOW()
                WHERE id = %s
                  AND delivery_partner_user_id = %s
                  AND status = 'arrived'
                """,
                (claim_id, g.user["id"])
            )

            if cur.rowcount != 1:
                raise RuntimeError("Delivery completion update failed.")

            cur.execute(
                """
                INSERT INTO birthday_gift_events
                    (claim_id, actor_user_id, event_type, description)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    claim_id,
                    g.user["id"],
                    "delivery_handover_verified",
                    "Customer handover OTP verified. Birthday gift delivered."
                )
            )

            customer = claim

        db.commit()

    except ValueError as exc:
        if db.open:
            db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("delivery_partner_dashboard"))

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Handover OTP verification failed for claim %s", claim_id
        )
        flash("Could not verify handover. Please try again.", "danger")
        return redirect(url_for("delivery_partner_dashboard"))

    # Notifications and email happen only after the delivery transaction commits.
    try:
        _subscription_notify(
            customer["user_id"],
            "Your KIYARA birthday gift has been delivered",
            "Your birthday gift was handed over successfully after OTP verification.",
            url_for("customer_birthday_gift", claim_id=claim_id)
        )
    except Exception:
        current_app.logger.exception(
            "Delivered notification failed for claim %s", claim_id
        )

    try:
        _send_birthday_delivery_email(
            customer["email"],
            customer["full_name"],
            claim_id,
            customer["product_name_snapshot"],
            customer["tracking_reference"],
            customer["delivery_person_name"],
            "delivered"
        )
    except Exception:
        current_app.logger.exception(
            "Delivered email failed for claim %s", claim_id
        )

    try:
        _subscription_notify_admins(
            "Birthday gift delivered",
            (
                "Birthday delivery #" + str(claim_id)
                + " was completed after customer OTP verification."
            ),
            url_for("admin_birthday_gifts")
        )
    except Exception:
        current_app.logger.exception(
            "Admin delivery notification failed for claim %s", claim_id
        )

    flash(
        "Customer OTP verified. Birthday gift delivery completed successfully.",
        "success"
    )
    return redirect(url_for("delivery_partner_dashboard"))



# ============================================================
# ADMIN DASHBOARD
# ============================================================

@app.get("/admin/website-reviews")
@admin_required
def admin_website_reviews():
    """Read-only monitoring with safe admin-side filters."""

    from datetime import datetime

    # Summary statistics always cover ALL active customer reviews.
    stats = query_one(
        """
        SELECT
            COUNT(*) AS review_count,
            COALESCE(AVG(wer.rating), 0) AS average_rating,
            COALESCE(SUM(CASE WHEN wer.sentiment='positive' THEN 1 ELSE 0 END), 0) AS positive_count,
            COALESCE(SUM(CASE WHEN wer.sentiment='neutral' THEN 1 ELSE 0 END), 0) AS neutral_count,
            COALESCE(SUM(CASE WHEN wer.sentiment='negative' THEN 1 ELSE 0 END), 0) AS negative_count
        FROM website_experience_reviews wer
        JOIN users u ON u.id = wer.user_id
        WHERE wer.is_deleted=0
          AND u.role='customer'
          AND u.is_active=1
        """
    ) or {}

    search_text = request.args.get("search", "").strip()[:100]
    rating_filter = request.args.get("rating", "").strip()
    sentiment_filter = request.args.get("sentiment", "").strip().lower()
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()

    conditions = [
        "wer.is_deleted=0",
        "u.role='customer'",
        "u.is_active=1"
    ]
    params = []
    filter_error = ""

    if search_text:
        conditions.append(
            "(LOWER(COALESCE(u.full_name,'')) LIKE %s "
            "OR LOWER(COALESCE(wer.review_text,'')) LIKE %s)"
        )
        search_pattern = "%" + search_text.lower() + "%"
        params.extend([search_pattern, search_pattern])

    if rating_filter in ("1", "2", "3", "4", "5"):
        conditions.append("wer.rating=%s")
        params.append(int(rating_filter))
    else:
        rating_filter = ""

    if sentiment_filter in ("positive", "neutral", "negative"):
        conditions.append("wer.sentiment=%s")
        params.append(sentiment_filter)
    else:
        sentiment_filter = ""

    valid_from = ""
    valid_to = ""

    for value, label in ((date_from, "From"), (date_to, "To")):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                filter_error = label + " date is invalid. Please select a valid date."
                if label == "From":
                    date_from = ""
                else:
                    date_to = ""

    if date_from:
        valid_from = date_from
    if date_to:
        valid_to = date_to

    if valid_from and valid_to and valid_from > valid_to:
        filter_error = "From date cannot be later than To date."
        valid_from = ""
        valid_to = ""
        date_from = ""
        date_to = ""

    if valid_from:
        conditions.append("DATE(wer.created_at)>=%s")
        params.append(valid_from)

    if valid_to:
        conditions.append("DATE(wer.created_at)<=%s")
        params.append(valid_to)

    where_sql = " AND ".join(conditions)

    reviews = query_all(
        """
        SELECT
            wer.id,
            wer.rating,
            wer.review_text,
            wer.sentiment,
            wer.sentiment_source,
            wer.created_at,
            u.full_name,
            u.profile_image_url
        FROM website_experience_reviews wer
        JOIN users u ON u.id = wer.user_id
        WHERE """ + where_sql + """
        ORDER BY wer.created_at DESC, wer.id DESC
        """,
        tuple(params)
    )

    filters = {
        "search": search_text,
        "rating": rating_filter,
        "sentiment": sentiment_filter,
        "date_from": date_from,
        "date_to": date_to
    }

    return render_template(
        "admin/website_reviews.html",
        stats=stats,
        reviews=reviews,
        filters=filters,
        filter_error=filter_error
    )


@app.get("/admin")
@admin_required
def admin_dashboard():

    stats = {
        "products": query_one(
            "SELECT COUNT(*) AS n FROM products"
        )["n"],

        "customers": query_one(
            """
            SELECT COUNT(*) AS n
            FROM users
            WHERE role='customer'
            """
        )["n"],

        "orders": query_one(
            "SELECT COUNT(*) AS n FROM orders"
        )["n"],

        "reviews_pending": query_one(
            """
            SELECT COUNT(*) AS n
            FROM reviews
            WHERE is_approved=0
            """
        )["n"],
    }

    latest_products = query_all(
        """
        SELECT
            p.id,
            p.name,
            p.price,
            p.stock_quantity,
            p.is_active,
            c.name AS category_name
        FROM products p
        JOIN categories c ON c.id=p.category_id
        ORDER BY p.created_at DESC
        LIMIT 10
        """
    )

    return render_template(
        "admin/dashboard.html",
        stats=stats,
        products=latest_products
    )





# ============================================================
# ADMIN REGISTERED CUSTOMERS
# Read-only customer and financial reporting
# ============================================================

@app.get("/admin/registered-customers")
@admin_required
def admin_registered_customers():
    search_text = request.args.get("q", "").strip()[:100]
    page = request.args.get("page", 1, type=int) or 1
    page = max(1, min(page, 100000))
    per_page = 25
    offset = (page - 1) * per_page

    where_sql = "WHERE u.role='customer'"
    params = []

    if search_text:
        where_sql += """
            AND (
                u.full_name LIKE %s
                OR u.email LIKE %s
                OR u.phone LIKE %s
            )
        """
        pattern = "%" + search_text + "%"
        params.extend([pattern, pattern, pattern])

    count_row = query_one(
        f"SELECT COUNT(*) AS total FROM users u {where_sql}",
        tuple(params)
    ) or {}
    total_customers = int(count_row.get("total") or 0)

    customers = query_all(
        f"""
        SELECT
            u.id,
            u.full_name,
            u.email,
            u.phone,
            u.profile_image_url,
            u.created_at,
            (
                SELECT COUNT(*)
                FROM orders o
                WHERE o.user_id=u.id
            ) AS total_orders,
            (
                SELECT COUNT(*)
                FROM orders o
                WHERE o.user_id=u.id
                  AND o.status='delivered'
            ) AS delivered_orders
        FROM users u
        {where_sql}
        ORDER BY u.created_at DESC, u.id DESC
        LIMIT %s OFFSET %s
        """,
        tuple(params + [per_page, offset])
    )

    total_pages = max(1, (total_customers + per_page - 1) // per_page)

    return render_template(
        "admin/registercustomer.html",
        customers=customers,
        search_text=search_text,
        page=page,
        total_pages=total_pages,
        total_customers=total_customers
    )


@app.get("/admin/registered-customers/<int:user_id>")
@admin_required
def admin_registered_customer_profile(user_id):
    customer = query_one(
        """
        SELECT
            id, full_name, email, phone, date_of_birth,
            village, mandal, profile_image_url,
            is_active, email_verified_at, last_login_at,
            created_at
        FROM users
        WHERE id=%s AND role='customer'
        """,
        (user_id,)
    )

    if not customer:
        abort(404)

    addresses = query_all(
        """
        SELECT
            id, recipient_name, phone,
            address_line1, address_line2, landmark,
            city, district, state, postal_code, country,
            address_type, is_default
        FROM addresses
        WHERE user_id=%s
        ORDER BY is_default DESC, id DESC
        """,
        (user_id,)
    )

    summary = query_one(
        """
        SELECT
            COUNT(*) AS total_orders,
            COALESCE(SUM(status='delivered'), 0) AS delivered_orders,
            COALESCE(SUM(status='cancelled'), 0) AS cancelled_orders,
            COALESCE(SUM(status='refunded'), 0) AS refunded_orders,
            COALESCE(SUM(
                status IN (
                    'pending','confirmed','processing',
                    'packed','out_for_delivery'
                )
            ), 0) AS active_orders,
            COALESCE(SUM(total_amount), 0) AS total_order_value
        FROM orders
        WHERE user_id=%s
        """,
        (user_id,)
    ) or {}

    # Payment collection is calculated independently from order totals.
    # A refunded payment record represents an amount previously collected.
    payment_summary = query_one(
        """
        SELECT COALESCE(SUM(p.amount), 0) AS gross_collected
        FROM payments p
        INNER JOIN orders o ON o.id=p.order_id
        WHERE o.user_id=%s
          AND p.status IN ('captured','refunded')
        """,
        (user_id,)
    ) or {}

    refund_summary = query_one(
        """
        SELECT COALESCE(SUM(r.requested_amount), 0) AS processed_refunds
        FROM razorpay_refunds r
        INNER JOIN orders o ON o.id=r.order_id
        WHERE o.user_id=%s
          AND r.status='processed'
        """,
        (user_id,)
    ) or {}

    payments = query_all(
        """
        SELECT
            p.id AS payment_id,
            p.order_id,
            o.order_number,
            p.provider,
            p.provider_payment_id,
            p.amount,
            p.currency,
            p.status AS payment_status,
            p.paid_at,
            r.requested_amount AS refund_amount,
            r.status AS refund_status,
            r.gateway_refund_id,
            r.processed_at AS refund_processed_at
        FROM payments p
        INNER JOIN orders o ON o.id=p.order_id
        LEFT JOIN razorpay_refunds r ON r.payment_id=p.id
        WHERE o.user_id=%s
        ORDER BY p.created_at DESC, p.id DESC
        """,
        (user_id,)
    )

    orders = query_all(
        """
        SELECT
            id, order_number, status, payment_status,
            payment_method, subtotal, delivery_charge,
            discount_amount, tax_amount, total_amount,
            placed_at, delivered_at, cancelled_at
        FROM orders
        WHERE user_id=%s
        ORDER BY placed_at DESC, id DESC
        """,
        (user_id,)
    )

    order_items = query_all(
        """
        SELECT
            oi.id, oi.order_id, oi.product_name,
            oi.product_sku, oi.product_image_url,
            oi.unit_price, oi.unit_label,
            oi.quantity, oi.line_total
        FROM order_items oi
        INNER JOIN orders o ON o.id=oi.order_id
        WHERE o.user_id=%s
        ORDER BY o.placed_at DESC, oi.id ASC
        """,
        (user_id,)
    )

    items_by_order = {}
    for item in order_items:
        items_by_order.setdefault(item["order_id"], []).append(item)

    for order in orders:
        order["items"] = items_by_order.get(order["id"], [])

    gross_collected = payment_summary.get("gross_collected") or 0
    processed_refunds = refund_summary.get("processed_refunds") or 0
    net_received = gross_collected - processed_refunds

    return render_template(
        "admin/customer_profile.html",
        customer=customer,
        addresses=addresses,
        summary=summary,
        payments=payments,
        orders=orders,
        gross_collected=gross_collected,
        processed_refunds=processed_refunds,
        net_received=net_received
    )


# ============================================================
# CUSTOMER PERSONAL ANALYTICS
# ============================================================

def _customer_analytics_value(value, default=0):
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _build_customer_analytics(user_id):
    import pandas as pd
    import numpy as np

    summary = query_one("""
        SELECT
            COUNT(*) AS total_orders,
            COALESCE(SUM(status='delivered'), 0) AS delivered_orders,
            COALESCE(SUM(status IN (
                'pending','confirmed','processing','packed',
                'out_for_delivery'
            )), 0) AS active_orders,
            COALESCE(SUM(status='cancelled'), 0) AS cancelled_orders,
            COALESCE(SUM(
                CASE WHEN payment_status='paid'
                AND status NOT IN ('cancelled','refunded')
                THEN total_amount ELSE 0 END
            ), 0) AS paid_spending,
            COALESCE(AVG(
                CASE WHEN payment_status='paid'
                AND status NOT IN ('cancelled','refunded')
                THEN total_amount ELSE NULL END
            ), 0) AS average_paid_order
        FROM orders WHERE user_id=%s
    """, (user_id,)) or {}

    monthly_rows = query_all("""
        SELECT DATE_FORMAT(placed_at, '%%Y-%%m') AS month_key,
               COUNT(*) AS order_count,
               COALESCE(SUM(
                   CASE WHEN payment_status='paid'
                   AND status NOT IN ('cancelled','refunded')
                   THEN total_amount ELSE 0 END
               ), 0) AS spending
        FROM orders
        WHERE user_id=%s
          AND placed_at >= DATE_SUB(CURDATE(), INTERVAL 11 MONTH)
        GROUP BY DATE_FORMAT(placed_at, '%%Y-%%m')
        ORDER BY month_key
    """, (user_id,))

    status_rows = query_all("""
        SELECT status, COUNT(*) AS total
        FROM orders WHERE user_id=%s
        GROUP BY status ORDER BY total DESC
    """, (user_id,))

    payment_rows = query_all("""
        SELECT payment_method, COUNT(*) AS total
        FROM orders
        WHERE user_id=%s AND payment_status='paid'
          AND status NOT IN ('cancelled','refunded')
        GROUP BY payment_method ORDER BY total DESC
    """, (user_id,))

    product_rows = query_all("""
        SELECT oi.product_name,
               SUM(oi.quantity) AS quantity,
               MAX(COALESCE(
                   NULLIF(oi.product_image_url,''),
                   NULLIF(p.image_url,'')
               )) AS image_url
        FROM order_items oi
        INNER JOIN orders o ON o.id=oi.order_id
        LEFT JOIN products p ON p.id=oi.product_id
        WHERE o.user_id=%s
          AND o.status NOT IN ('cancelled','refunded')
        GROUP BY oi.product_id, oi.product_name
        ORDER BY quantity DESC LIMIT 8
    """, (user_id,))

    category_rows = query_all("""
        SELECT COALESCE(c.name,'Other') AS category_name,
               SUM(oi.quantity) AS quantity
        FROM order_items oi
        INNER JOIN orders o ON o.id=oi.order_id
        LEFT JOIN products p ON p.id=oi.product_id
        LEFT JOIN categories c ON c.id=p.category_id
        WHERE o.user_id=%s
          AND o.status NOT IN ('cancelled','refunded')
        GROUP BY COALESCE(c.name,'Other')
        ORDER BY quantity DESC LIMIT 8
    """, (user_id,))

    simple_subscriptions = query_all("""
        SELECT status, COUNT(*) AS total
        FROM subscriptions WHERE user_id=%s
        GROUP BY status
    """, (user_id,))

    subscription_plans = query_all("""
        SELECT status, COUNT(*) AS total
        FROM subscription_plans WHERE user_id=%s
        GROUP BY status
    """, (user_id,))

    delivery_rows = query_all("""
        SELECT sd.status, COUNT(*) AS total
        FROM subscription_deliveries sd
        INNER JOIN subscriptions s ON s.id=sd.subscription_id
        WHERE s.user_id=%s
        GROUP BY sd.status
    """, (user_id,))

    delivery_average = query_one("""
        SELECT AVG(TIMESTAMPDIFF(MINUTE, placed_at, delivered_at))
               AS average_delivery_minutes
        FROM orders
        WHERE user_id=%s AND status='delivered'
          AND placed_at IS NOT NULL AND delivered_at IS NOT NULL
    """, (user_id,)) or {}

    wishlist = query_one("""
        SELECT COUNT(wi.id) AS total
        FROM wishlists w
        LEFT JOIN wishlist_items wi ON wi.wishlist_id=w.id
        WHERE w.user_id=%s
    """, (user_id,)) or {}

    cart = query_one("""
        SELECT COALESCE(SUM(ci.quantity),0) AS total
        FROM carts c
        LEFT JOIN cart_items ci ON ci.cart_id=c.id
        WHERE c.user_id=%s
    """, (user_id,)) or {}

    recent_orders = query_all("""
        SELECT id, order_number, status, payment_status, total_amount, placed_at
        FROM orders WHERE user_id=%s
        ORDER BY placed_at DESC LIMIT 5
    """, (user_id,))

    recent_order_items = query_all("""
        SELECT o.id AS order_id, oi.product_name,
               oi.product_image_url, oi.quantity,
               oi.unit_price, oi.line_total
        FROM order_items oi
        INNER JOIN orders o ON o.id=oi.order_id
        WHERE o.user_id=%s
          AND o.id IN (
              SELECT recent.id FROM (
                  SELECT id FROM orders
                  WHERE user_id=%s
                  ORDER BY placed_at DESC LIMIT 5
              ) AS recent
          )
        ORDER BY o.placed_at DESC, oi.id ASC
    """, (user_id, user_id))

    items_by_order = {}
    for item in recent_order_items:
        order_id = item.get("order_id")
        items_by_order.setdefault(order_id, []).append({
            "product_name": str(item.get("product_name") or "Product"),
            "image_url": str(item.get("product_image_url") or ""),
            "quantity": int(item.get("quantity") or 0),
            "unit_price": _customer_analytics_value(item.get("unit_price")),
            "line_total": _customer_analytics_value(item.get("line_total"))
        })

    periods = pd.period_range(
        end=pd.Timestamp.now().to_period("M"), periods=12, freq="M"
    )
    monthly_lookup = {
        str(row["month_key"]): row
        for row in monthly_rows if row.get("month_key")
    }

    month_labels = [p.strftime("%b %Y") for p in periods]
    order_values = [
        int(monthly_lookup.get(str(p), {}).get("order_count") or 0)
        for p in periods
    ]
    spending_values = [
        _customer_analytics_value(
            monthly_lookup.get(str(p), {}).get("spending")
        )
        for p in periods
    ]

    monthly_average = float(np.mean(
        np.asarray(order_values, dtype=float)
    )) if order_values else 0.0

    def chart(rows, label, value):
        return {
            "labels": [str(r.get(label) or "Other") for r in rows],
            "values": [int(r.get(value) or 0) for r in rows]
        }

    recent = []
    for row in recent_orders:
        placed = row.get("placed_at")
        recent.append({
            "order_number": str(row.get("order_number") or ""),
            "status": str(row.get("status") or ""),
            "payment_status": str(row.get("payment_status") or ""),
            "total_amount": _customer_analytics_value(
                row.get("total_amount")
            ),
            "placed_at": (
                placed.isoformat() if hasattr(placed, "isoformat")
                else str(placed or "")
            ),
            "items": items_by_order.get(row.get("id"), [])
        })

    return {
        "summary": {
            "total_orders": int(summary.get("total_orders") or 0),
            "delivered_orders": int(summary.get("delivered_orders") or 0),
            "active_orders": int(summary.get("active_orders") or 0),
            "cancelled_orders": int(summary.get("cancelled_orders") or 0),
            "paid_spending": _customer_analytics_value(
                summary.get("paid_spending")
            ),
            "average_paid_order": _customer_analytics_value(
                summary.get("average_paid_order")
            ),
            "wishlist_items": int(wishlist.get("total") or 0),
            "cart_quantity": int(cart.get("total") or 0),
            "average_delivery_minutes": _customer_analytics_value(
                delivery_average.get("average_delivery_minutes")
            ),
            "monthly_average_orders": round(monthly_average, 2)
        },
        "monthly": {
            "labels": month_labels,
            "orders": order_values,
            "spending": spending_values
        },
        "order_status": chart(status_rows, "status", "total"),
        "payment_methods": chart(payment_rows, "payment_method", "total"),
        "top_products": {
            "labels": [str(r.get("product_name") or "Product") for r in product_rows],
            "values": [int(r.get("quantity") or 0) for r in product_rows],
            "images": [str(r.get("image_url") or "") for r in product_rows]
        },
        "categories": chart(category_rows, "category_name", "quantity"),
        "subscriptions": chart(simple_subscriptions, "status", "total"),
        "subscription_plans": chart(subscription_plans, "status", "total"),
        "subscription_deliveries": chart(delivery_rows, "status", "total"),
        "recent_orders": recent,
        "updated_at": datetime.now().astimezone().isoformat()
    }


@app.get("/user-analytics")
@login_required
def user_analytics():
    if g.user.get("role") != "customer":
        abort(403)
    return render_template("user/useranalytics.html")


@app.get("/api/customer/analytics")
@login_required
def customer_analytics_api():
    if g.user.get("role") != "customer":
        abort(403)

    try:
        data = _build_customer_analytics(g.user["id"])
        return jsonify({"success": True, "data": data})
    except Exception:
        current_app.logger.exception(
            "Customer analytics failed for customer id %s",
            g.user["id"]
        )
        return jsonify({
            "success": False,
            "message": "Analytics are temporarily unavailable."
        }), 500


# ============================================================
# ADMIN SALES ANALYTICS
# ============================================================

def _analytics_date_range():
    """Validate analytics date filters; default to the current month."""
    today = datetime.now().date()
    default_start = today.replace(day=1)
    raw_start = (request.args.get("start_date") or "").strip()
    raw_end = (request.args.get("end_date") or "").strip()
    try:
        start_date = datetime.strptime(raw_start, "%Y-%m-%d").date() if raw_start else default_start
        end_date = datetime.strptime(raw_end, "%Y-%m-%d").date() if raw_end else today
    except ValueError:
        raise ValueError("Choose valid start and end dates.")
    if start_date > end_date:
        raise ValueError("Start date cannot be after end date.")
    if (end_date - start_date).days > 3660:
        raise ValueError("Choose a date range of 10 years or less.")
    return start_date, end_date


def _analytics_payment_join():
    """One payment summary row per order prevents duplicate order totals."""
    return """
        LEFT JOIN (
            SELECT
                order_id,
                SUM(CASE WHEN status IN ('captured', 'refunded')
                         THEN amount ELSE 0 END) AS gross_received,
                SUM(CASE WHEN status='refunded'
                         THEN amount ELSE 0 END) AS refunded_amount,
                SUM(CASE WHEN status='captured'
                         THEN amount ELSE 0 END) AS currently_retained,
                MAX(CASE WHEN status IN ('captured', 'refunded')
                         THEN COALESCE(paid_at, created_at) END) AS revenue_date
            FROM payments
            GROUP BY order_id
        ) payment_summary ON payment_summary.order_id = orders.id
    """


def _get_analytics_data(start_date, end_date, period="monthly"):
    """Read current sales and order analytics directly from the database."""
    period_expressions = {
        "daily": "DATE(COALESCE(payment_summary.revenue_date, orders.placed_at))",
        "weekly": "YEARWEEK(COALESCE(payment_summary.revenue_date, orders.placed_at), 3)",
        "monthly": "DATE_FORMAT(COALESCE(payment_summary.revenue_date, orders.placed_at), '%%Y-%%m')",
        "yearly": "YEAR(COALESCE(payment_summary.revenue_date, orders.placed_at))",
    }
    if period not in period_expressions:
        period = "monthly"

    payment_join = _analytics_payment_join()
    date_filter = """
        DATE(COALESCE(payment_summary.revenue_date, orders.placed_at))
        BETWEEN %s AND %s
    """

    summary = query_one(
        f"""
        SELECT
            COALESCE(SUM(payment_summary.gross_received), 0) AS gross_received,
            COALESCE(SUM(payment_summary.refunded_amount), 0) AS refunded_amount,
            COALESCE(SUM(payment_summary.currently_retained), 0) AS net_revenue,
            COUNT(DISTINCT CASE
                WHEN payment_summary.gross_received > 0 THEN orders.id
            END) AS paid_orders,
            COUNT(DISTINCT orders.id) AS all_orders
        FROM orders
        {payment_join}
        WHERE {date_filter}
        """,
        (start_date, end_date)
    ) or {}

    status_summary = query_one(
        """
        SELECT
            SUM(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) AS cancelled_orders,
            SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending_orders,
            SUM(CASE WHEN status='refunded' OR payment_status='refunded'
                     THEN 1 ELSE 0 END) AS refunded_orders
        FROM orders
        WHERE DATE(placed_at) BETWEEN %s AND %s
        """,
        (start_date, end_date)
    ) or {}

    sales_rows = query_all(
        f"""
        SELECT
            {period_expressions[period]} AS period_key,
            COALESCE(SUM(payment_summary.gross_received), 0) AS sales_amount,
            COUNT(DISTINCT orders.id) AS order_count
        FROM orders
        JOIN (
            SELECT
                order_id,
                SUM(CASE WHEN status IN ('captured', 'refunded')
                         THEN amount ELSE 0 END) AS gross_received,
                MAX(CASE WHEN status IN ('captured', 'refunded')
                         THEN COALESCE(paid_at, created_at) END) AS revenue_date
            FROM payments
            GROUP BY order_id
        ) payment_summary ON payment_summary.order_id = orders.id
        WHERE DATE(COALESCE(payment_summary.revenue_date, orders.placed_at))
              BETWEEN %s AND %s
          AND payment_summary.gross_received > 0
        GROUP BY period_key
        ORDER BY period_key
        """,
        (start_date, end_date)
    )

    product_rows = query_all(
        """
        SELECT
            oi.product_name,
            COALESCE(SUM(oi.quantity), 0) AS quantity_sold,
            COALESCE(SUM(oi.line_total), 0) AS product_revenue,
            COUNT(DISTINCT orders.id) AS order_count
        FROM orders
        JOIN order_items oi ON oi.order_id = orders.id
        WHERE EXISTS (
            SELECT 1 FROM payments p
            WHERE p.order_id = orders.id
              AND p.status='captured'
              AND DATE(COALESCE(p.paid_at, p.created_at, orders.placed_at))
                  BETWEEN %s AND %s
        )
          AND orders.status NOT IN ('cancelled', 'refunded')
        GROUP BY oi.product_name
        ORDER BY product_revenue DESC, quantity_sold DESC
        """,
        (start_date, end_date)
    )

    return {
        "summary": summary,
        "status_summary": status_summary,
        "sales_rows": sales_rows,
        "product_rows": product_rows,
    }




@app.get("/api/admin/analytics/live")
@admin_required
def admin_analytics_live_api():
    """Read-only live admin analytics. Never writes business data."""
    try:
        start_date, end_date = _analytics_date_range()
    except ValueError as exc:
        return app.response_class(
            json.dumps({"error": str(exc)}),
            status=400,
            mimetype="application/json"
        )

    period = (request.args.get("period") or "monthly").strip().lower()
    if period not in {"daily", "weekly", "monthly", "yearly"}:
        period = "monthly"

    params = (start_date, end_date)

    # Captured collections exclude cancelled/refunded orders.
    collection = query_one("""
        SELECT
            COALESCE(SUM(CASE
                WHEN p.status='captured'
                 AND o.status NOT IN ('cancelled', 'refunded')
                THEN p.amount ELSE 0 END), 0) AS collected,
            COALESCE(SUM(CASE
                WHEN p.status='refunded'
                THEN p.amount ELSE 0 END), 0) AS refunded,
            COUNT(DISTINCT CASE
                WHEN p.status='captured'
                 AND o.status NOT IN ('cancelled', 'refunded')
                THEN o.id END) AS collected_orders
        FROM payments p
        JOIN orders o ON o.id=p.order_id
        WHERE DATE(COALESCE(p.paid_at, p.created_at)) BETWEEN %s AND %s
    """, params) or {}

    order_summary = query_one("""
        SELECT
            COUNT(*) AS all_orders,
            SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
            SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END) AS delivered,
            SUM(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) AS cancelled,
            SUM(CASE WHEN status='refunded'
                      OR payment_status='refunded'
                     THEN 1 ELSE 0 END) AS refunded_orders,
            SUM(CASE WHEN payment_method='cod'
                      AND payment_status='pending'
                      AND status NOT IN ('cancelled', 'refunded')
                     THEN 1 ELSE 0 END) AS pending_cod,
            SUM(CASE WHEN payment_method='cod'
                      AND payment_status='paid'
                      AND status='cancelled'
                     THEN 1 ELSE 0 END) AS cancelled_paid_cod,
            COALESCE(SUM(CASE
                WHEN payment_method='cod'
                 AND payment_status='paid'
                 AND status='cancelled'
                THEN total_amount ELSE 0 END), 0) AS cancelled_paid_cod_amount
        FROM orders
        WHERE DATE(placed_at) BETWEEN %s AND %s
    """, params) or {}

    status_rows = query_all("""
        SELECT status AS label, COUNT(*) AS value
        FROM orders
        WHERE DATE(placed_at) BETWEEN %s AND %s
        GROUP BY status ORDER BY value DESC
    """, params)

    payment_rows = query_all("""
        SELECT o.payment_method AS label,
               COUNT(DISTINCT o.id) AS value
        FROM orders o
        JOIN payments p ON p.order_id=o.id
        WHERE p.status='captured'
          AND o.status NOT IN ('cancelled', 'refunded')
          AND DATE(COALESCE(p.paid_at, p.created_at)) BETWEEN %s AND %s
        GROUP BY o.payment_method
    """, params)

    if period == "daily":
        period_sql = "DATE(COALESCE(p.paid_at, p.created_at))"
    elif period == "weekly":
        period_sql = "YEARWEEK(COALESCE(p.paid_at, p.created_at), 3)"
    elif period == "yearly":
        period_sql = "YEAR(COALESCE(p.paid_at, p.created_at))"
    else:
        period_sql = "DATE_FORMAT(COALESCE(p.paid_at, p.created_at), '%%Y-%%m')"

    sales_rows = query_all(f"""
        SELECT {period_sql} AS label,
               COALESCE(SUM(p.amount), 0) AS value
        FROM payments p
        JOIN orders o ON o.id=p.order_id
        WHERE p.status='captured'
          AND o.status NOT IN ('cancelled', 'refunded')
          AND DATE(COALESCE(p.paid_at, p.created_at)) BETWEEN %s AND %s
        GROUP BY label ORDER BY label
    """, params)

    product_rows = query_all("""
        SELECT oi.product_name AS label,
               COALESCE(SUM(oi.quantity), 0) AS quantity,
               COALESCE(SUM(oi.line_total), 0) AS value
        FROM order_items oi
        JOIN orders o ON o.id=oi.order_id
        WHERE o.status NOT IN ('cancelled', 'refunded')
          AND EXISTS (
              SELECT 1 FROM payments p
              WHERE p.order_id=o.id AND p.status='captured'
                AND DATE(COALESCE(p.paid_at, p.created_at)) BETWEEN %s AND %s
          )
        GROUP BY oi.product_name
        ORDER BY value DESC
        LIMIT 10
    """, params)

    category_rows = query_all("""
        SELECT COALESCE(c.name, 'Uncategorized') AS label,
               COALESCE(SUM(oi.quantity), 0) AS value
        FROM order_items oi
        JOIN orders o ON o.id=oi.order_id
        LEFT JOIN products p ON p.id=oi.product_id
        LEFT JOIN categories c ON c.id=p.category_id
        WHERE o.status NOT IN ('cancelled', 'refunded')
          AND EXISTS (
              SELECT 1 FROM payments pay
              WHERE pay.order_id=o.id AND pay.status='captured'
                AND DATE(COALESCE(pay.paid_at, pay.created_at)) BETWEEN %s AND %s
          )
        GROUP BY c.id, c.name
        ORDER BY value DESC
    """, params)

    customer_rows = query_all("""
        SELECT DATE_FORMAT(created_at, '%%Y-%%m') AS label,
               COUNT(*) AS value
        FROM users
        WHERE role='customer'
          AND DATE(created_at) BETWEEN %s AND %s
        GROUP BY label ORDER BY label
    """, params)

    customer_summary = query_one("""
        SELECT
            COUNT(*) AS total_customers,
            SUM(CASE WHEN is_active=1 THEN 1 ELSE 0 END) AS active_customers
        FROM users WHERE role='customer'
    """) or {}

    inventory_rows = query_all("""
        SELECT
            CASE
                WHEN stock_quantity <= 0 THEN 'Out of stock'
                WHEN stock_quantity <= low_stock_threshold THEN 'Low stock'
                ELSE 'In stock'
            END AS label,
            COUNT(*) AS value
        FROM products WHERE is_active=1
        GROUP BY label
    """)

    stock_products = query_all("""
        SELECT name, stock_quantity, low_stock_threshold
        FROM products
        WHERE is_active=1
          AND stock_quantity <= low_stock_threshold
        ORDER BY stock_quantity ASC, name ASC
        LIMIT 10
    """)

    review_rows = query_all("""
        SELECT rating AS label, COUNT(*) AS value
        FROM website_experience_reviews
        WHERE is_deleted=0
          AND DATE(created_at) BETWEEN %s AND %s
        GROUP BY rating ORDER BY rating
    """, params)

    sentiment_rows = query_all("""
        SELECT sentiment AS label, COUNT(*) AS value
        FROM website_experience_reviews
        WHERE is_deleted=0
          AND DATE(created_at) BETWEEN %s AND %s
        GROUP BY sentiment
    """, params)

    subscription_rows = query_all("""
        SELECT status AS label, COUNT(*) AS value
        FROM subscription_plans
        WHERE DATE(created_at) BETWEEN %s AND %s
        GROUP BY status
    """, params)

    delivery_rows = query_all("""
        SELECT status AS label, COUNT(*) AS value
        FROM subscription_deliveries
        WHERE DATE(created_at) BETWEEN %s AND %s
        GROUP BY status
    """, params)

    engagement = query_one("""
        SELECT
            (SELECT COUNT(*) FROM carts) AS carts,
            (SELECT COUNT(*) FROM cart_items) AS cart_items,
            (SELECT COUNT(*) FROM wishlists) AS wishlists,
            (SELECT COUNT(*) FROM wishlist_items) AS wishlist_items
    """) or {}

    data_quality = {
        "cancelled_paid_cod_orders": int(order_summary.get("cancelled_paid_cod") or 0),
        "cancelled_paid_cod_amount": float(order_summary.get("cancelled_paid_cod_amount") or 0),
        "delivered_unpaid_razorpay": int(query_one("""
            SELECT COUNT(*) AS total FROM orders
            WHERE status='delivered'
              AND payment_method='razorpay'
              AND payment_status='pending'
        """)["total"] or 0),
        "unapproved_product_reviews": int(query_one("""
            SELECT COUNT(*) AS total FROM reviews WHERE is_approved=0
        """)["total"] or 0)
    }

    # Normalize analytics output in memory only; original DB rows stay untouched.
    import pandas as pd
    import numpy as np

    def clean_rows(rows, label_key="label", value_key="value"):
        frame = pd.DataFrame(list(rows or []))
        if frame.empty or label_key not in frame or value_key not in frame:
            return []
        frame = frame[[label_key, value_key]].copy()
        frame[label_key] = frame[label_key].fillna("Unknown").astype(str)
        frame[value_key] = pd.to_numeric(frame[value_key], errors="coerce").fillna(0)
        frame = frame.drop_duplicates(subset=[label_key], keep="last")
        frame = frame[np.isfinite(frame[value_key])]
        return [
            {"label": str(row[label_key]), "value": float(row[value_key])}
            for _, row in frame.iterrows()
        ]

    payload = {
        "success": True,
        "period": period,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "updated_at": datetime.now().astimezone().isoformat(),
        "kpis": {
            "collected": float(collection.get("collected") or 0),
            "refunded": float(collection.get("refunded") or 0),
            "net_collected": float(collection.get("collected") or 0) - float(collection.get("refunded") or 0),
            "collected_orders": int(collection.get("collected_orders") or 0),
            "all_orders": int(order_summary.get("all_orders") or 0),
            "pending_orders": int(order_summary.get("pending") or 0),
            "delivered_orders": int(order_summary.get("delivered") or 0),
            "cancelled_orders": int(order_summary.get("cancelled") or 0),
            "pending_cod": int(order_summary.get("pending_cod") or 0),
            "customers": int(customer_summary.get("total_customers") or 0),
            "active_customers": int(customer_summary.get("active_customers") or 0)
        },
        "engagement": {key: int(value or 0) for key, value in engagement.items()},
        "data_quality": data_quality,
        "charts": {
            "sales": clean_rows(sales_rows),
            "order_status": clean_rows(status_rows),
            "payment_methods": clean_rows(payment_rows),
            "products": clean_rows(product_rows),
            "categories": clean_rows(category_rows),
            "customer_growth": clean_rows(customer_rows),
            "inventory": clean_rows(inventory_rows),
            "ratings": clean_rows(review_rows),
            "sentiment": clean_rows(sentiment_rows),
            "subscriptions": clean_rows(subscription_rows),
            "deliveries": clean_rows(delivery_rows)
        },
        "product_quantities": [
            {
                "label": str(row.get("label") or "Unknown"),
                "quantity": int(row.get("quantity") or 0),
                "value": float(row.get("value") or 0)
            }
            for row in product_rows
        ],
        "low_stock_products": [
            {
                "name": str(row.get("name") or "Unknown"),
                "stock": int(row.get("stock_quantity") or 0),
                "threshold": int(row.get("low_stock_threshold") or 0)
            }
            for row in stock_products
        ]
    }

    return app.response_class(
        json.dumps(payload, default=str, allow_nan=False),
        mimetype="application/json"
    )





@app.get("/api/admin/analytics/advanced")
@admin_required
def admin_analytics_advanced_api():
    """Read-only advanced business intelligence using existing database tables."""
    try:
        start_date, end_date = _analytics_date_range()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    end_exclusive = end_date + timedelta(days=1)
    period_days = max(1, (end_date - start_date).days + 1)
    previous_start = start_date - timedelta(days=period_days)

    def as_int(value):
        return int(value or 0)

    def as_float(value):
        return round(float(value or 0), 2)

    def summary_for_period(period_start, period_end):
        row = query_one("""
            SELECT
                COUNT(DISTINCT o.id) AS order_count,
                COALESCE(SUM(p.amount), 0) AS collected
            FROM orders o
            LEFT JOIN (
                SELECT order_id, SUM(amount) AS amount
                FROM payments
                WHERE status = 'captured'
                GROUP BY order_id
            ) p ON p.order_id = o.id
            WHERE o.placed_at >= %s AND o.placed_at < %s
        """, (period_start, period_end))
        return {
            "orders": as_int((row or {}).get("order_count")),
            "collected": as_float((row or {}).get("collected"))
        }

    current = summary_for_period(start_date, end_exclusive)
    previous = summary_for_period(previous_start, start_date)

    if previous["collected"] > 0:
        sales_change_pct = round(
            ((current["collected"] - previous["collected"])
             / previous["collected"]) * 100, 2
        )
    else:
        sales_change_pct = None

    monthly_rows = query_all("""
        SELECT
            DATE_FORMAT(o.placed_at, '%%Y-%%m') AS month,
            COUNT(DISTINCT o.id) AS orders,
            COALESCE(SUM(p.amount), 0) AS collected
        FROM orders o
        LEFT JOIN (
            SELECT order_id, SUM(amount) AS amount
            FROM payments
            WHERE status = 'captured'
            GROUP BY order_id
        ) p ON p.order_id = o.id
        WHERE o.placed_at >= %s AND o.placed_at < %s
        GROUP BY DATE_FORMAT(o.placed_at, '%%Y-%%m')
        ORDER BY month
    """, (start_date, end_exclusive))

    monthly_sales = [
        {
            "month": str(row.get("month") or ""),
            "orders": as_int(row.get("orders")),
            "collected": as_float(row.get("collected"))
        }
        for row in monthly_rows
    ]

    forecast_available = len(monthly_sales) >= 6
    forecast_value = None
    forecast_note = (
        "At least 6 months of monthly history is required for this "
        "simple trend estimate."
    )

    if forecast_available:
        recent_values = [item["collected"] for item in monthly_sales[-3:]]
        forecast_value = round(sum(recent_values) / len(recent_values), 2)
        forecast_note = (
            "Indicative next-month baseline using the average of the "
            "latest 3 available months; not a guaranteed prediction."
        )

    segment_rows = query_all("""
        SELECT segment, COUNT(*) AS customers
        FROM (
            SELECT
                u.id,
                CASE
                    WHEN COUNT(o.id) = 0 THEN 'No orders'
                    WHEN COUNT(o.id) = 1 THEN 'One-time'
                    WHEN COUNT(o.id) BETWEEN 2 AND 4 THEN 'Repeat'
                    ELSE 'Loyal'
                END AS segment
            FROM users u
            LEFT JOIN orders o
                ON o.user_id = u.id
                AND o.placed_at >= %s
                AND o.placed_at < %s
            WHERE u.role = 'customer'
            GROUP BY u.id
        ) customer_segments
        GROUP BY segment
        ORDER BY FIELD(segment, 'No orders', 'One-time', 'Repeat', 'Loyal')
    """, (start_date, end_exclusive))

    segments = [
        {
            "segment": str(row.get("segment") or "Unknown"),
            "customers": as_int(row.get("customers"))
        }
        for row in segment_rows
    ]

    repeat_customers = sum(
        item["customers"] for item in segments
        if item["segment"] in ("Repeat", "Loyal")
    )
    total_segmented = sum(item["customers"] for item in segments)
    customers_with_orders = sum(
        item["customers"] for item in segments
        if item["segment"] != "No orders"
    )
    repeat_rate = (
        round(repeat_customers / customers_with_orders * 100, 2)
        if customers_with_orders else 0
    )

    stock_rows = query_all("""
        SELECT name, stock_quantity, low_stock_threshold
        FROM products
        WHERE is_active = 1
          AND stock_quantity <= low_stock_threshold
        ORDER BY stock_quantity ASC, name ASC
    """)

    low_stock = [
        {
            "name": str(row.get("name") or "Unknown"),
            "stock": as_int(row.get("stock_quantity")),
            "threshold": as_int(row.get("low_stock_threshold"))
        }
        for row in stock_rows
    ]

    subscription_rows = query_all("""
        SELECT status, COUNT(*) AS total
        FROM subscriptions
        GROUP BY status
        ORDER BY status
    """)

    plan_rows = query_all("""
        SELECT
            status,
            COUNT(*) AS total,
            COALESCE(SUM(amount_due), 0) AS amount_due
        FROM subscription_plans
        GROUP BY status
        ORDER BY status
    """)

    delivery_rows = query_all("""
        SELECT status, COUNT(*) AS total
        FROM subscription_deliveries
        GROUP BY status
        ORDER BY status
    """)

    unapproved = query_one("""
        SELECT COUNT(*) AS total
        FROM reviews
        WHERE is_approved = 0
    """)

    cancelled_cod = query_one("""
        SELECT COUNT(DISTINCT o.id) AS total
        FROM orders o
        INNER JOIN payments p ON p.order_id = o.id
        WHERE LOWER(o.status) = 'cancelled'
          AND LOWER(o.payment_method) = 'cod'
          AND LOWER(p.status) = 'captured'
    """)

    delivered_unpaid = query_one("""
        SELECT COUNT(*) AS total
        FROM orders
        WHERE LOWER(status) = 'delivered'
          AND LOWER(payment_method) = 'razorpay'
          AND LOWER(COALESCE(payment_status, '')) NOT IN
              ('paid', 'captured', 'refunded')
    """)

    anomalies = {
        "cancelled_cod_with_captured_payment": as_int(
            (cancelled_cod or {}).get("total")
        ),
        "delivered_razorpay_without_paid_status": as_int(
            (delivered_unpaid or {}).get("total")
        ),
        "unapproved_product_reviews": as_int(
            (unapproved or {}).get("total")
        )
    }

    insights = []

    if low_stock:
        insights.append(
            str(len(low_stock)) +
            " active product(s) are at or below their configured stock threshold."
        )
    else:
        insights.append(
            "No active products are currently at or below their stock threshold."
        )

    if repeat_rate:
        insights.append(
            "Repeat and loyal customers represent " +
            str(repeat_rate) + "% of customer accounts in the selected period."
        )
    else:
        insights.append(
            "No repeat-order customer activity was found in the selected period."
        )

    if not forecast_available:
        insights.append(
            "Sales forecasting is withheld because the available monthly history "
            "is not sufficient."
        )

    if any(anomalies.values()):
        insights.append(
            "One or more data-quality checks require administrative review."
        )
    else:
        insights.append(
            "The configured Advanced BI exception checks found no matching records."
        )

    payload = {
        "success": True,
        "date_range": {
            "start": start_date.isoformat(),
            "end": end_date.isoformat()
        },
        "sales_comparison": {
            "current": current,
            "previous_equal_length_period": previous,
            "collected_change_percent": sales_change_pct
        },
        "monthly_sales": monthly_sales,
        "forecast": {
            "available": forecast_available,
            "next_month_baseline": forecast_value,
            "note": forecast_note
        },
        "customer_intelligence": {
            "segments": segments,
            "repeat_and_loyal_customers": repeat_customers,
            "customers_with_orders": customers_with_orders,
            "total_segmented_customers": total_segmented,
            "repeat_customer_rate_percent": repeat_rate
        },
        "inventory_intelligence": {
            "low_stock_count": len(low_stock),
            "low_stock_products": low_stock
        },
        "subscription_intelligence": {
            "subscriptions": [
                {
                    "status": str(row.get("status") or "Unknown"),
                    "total": as_int(row.get("total"))
                }
                for row in subscription_rows
            ],
            "plans": [
                {
                    "status": str(row.get("status") or "Unknown"),
                    "total": as_int(row.get("total")),
                    "amount_due": as_float(row.get("amount_due"))
                }
                for row in plan_rows
            ],
            "deliveries": [
                {
                    "status": str(row.get("status") or "Unknown"),
                    "total": as_int(row.get("total"))
                }
                for row in delivery_rows
            ]
        },
        "anomalies": anomalies,
        "insights": insights,
        "profitability": {
            "available": False,
            "note": (
                "Product purchase-cost data was not found in the inspected "
                "products schema. Profit and margin are therefore not calculated."
            )
        },
        "updated_at": datetime.now(timezone.utc).isoformat()
    }

    return jsonify(payload)



@app.get("/admin/analytics")
@admin_required
def admin_analytics():
    try:
        start_date, end_date = _analytics_date_range()
    except ValueError as exc:
        flash(str(exc), "warning")
        today = datetime.now().date()
        start_date = today.replace(day=1)
        end_date = today

    period = (request.args.get("period") or "monthly").strip().lower()
    if period not in {"daily", "weekly", "monthly", "yearly"}:
        period = "monthly"

    data = _get_analytics_data(start_date, end_date, period)
    return render_template(
        "admin/analytics.html",
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
        period=period,
        summary=data["summary"],
        status_summary=data["status_summary"],
        sales_rows=data["sales_rows"],
        product_rows=data["product_rows"],
    )


@app.get("/admin/analytics/pdf")
@admin_required
def admin_analytics_pdf():
    try:
        start_date, end_date = _analytics_date_range()
    except ValueError as exc:
        flash(str(exc), "warning")
        return redirect(url_for("admin_analytics"))

    period = (request.args.get("period") or "monthly").strip().lower()
    if period not in {"daily", "weekly", "monthly", "yearly"}:
        period = "monthly"

    data = _get_analytics_data(start_date, end_date, period)
    summary = data["summary"]
    status_summary = data["status_summary"]

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A4,
        rightMargin=15 * mm, leftMargin=15 * mm,
        topMargin=15 * mm, bottomMargin=15 * mm
    )
    styles = getSampleStyleSheet()
    story = [
        Paragraph("KIYARA DAIRY", ParagraphStyle(
            "AnalyticsTitle", parent=styles["Title"],
            textColor=colors.HexColor("#166534"), alignment=TA_CENTER
        )),
        Paragraph("SALES ANALYTICS REPORT", ParagraphStyle(
            "AnalyticsSubtitle", parent=styles["Heading2"],
            alignment=TA_CENTER
        )),
        Paragraph(
            f"Report period: {start_date.strftime('%d-%m-%Y')} to {end_date.strftime('%d-%m-%Y')}",
            styles["Normal"]
        ),
        Spacer(1, 10),
    ]

    def _money(value):
        return f"Rs. {Decimal(str(value or 0)):,.2f}"

    summary_data = [
        ["Metric", "Value"],
        ["Gross money received", _money(summary.get("gross_received"))],
        ["Refunded amount", _money(summary.get("refunded_amount"))],
        ["Net revenue after refunds", _money(summary.get("net_revenue"))],
        ["Paid orders", str(summary.get("paid_orders") or 0)],
        ["Cancelled orders", str(status_summary.get("cancelled_orders") or 0)],
        ["Pending orders", str(status_summary.get("pending_orders") or 0)],
        ["Refunded orders", str(status_summary.get("refunded_orders") or 0)],
    ]
    summary_table = Table(summary_data, colWidths=[95 * mm, 65 * mm], repeatRows=1)
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#166534")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
        ("PADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.extend([summary_table, Spacer(1, 14), Paragraph("Sales by period", styles["Heading2"])])

    sales_data = [["Period", "Gross sales", "Orders"]]
    for row in data["sales_rows"]:
        sales_data.append([
            str(row.get("period_key") or ""),
            _money(row.get("sales_amount")),
            str(row.get("order_count") or 0),
        ])
    if len(sales_data) == 1:
        sales_data.append(["No sales in selected dates", _money(0), "0"])
    sales_table = Table(sales_data, colWidths=[65 * mm, 60 * mm, 35 * mm], repeatRows=1)
    sales_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#166534")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    story.extend([sales_table, Spacer(1, 14), Paragraph("Product-wise sales", styles["Heading2"])])

    product_data = [["Product", "Qty sold", "Revenue", "Orders"]]
    for row in data["product_rows"]:
        product_data.append([
            str(row.get("product_name") or "Product")[:55],
            str(row.get("quantity_sold") or 0),
            _money(row.get("product_revenue")),
            str(row.get("order_count") or 0),
        ])
    if len(product_data) == 1:
        product_data.append(["No product sales", "0", _money(0), "0"])
    product_table = Table(product_data, colWidths=[70 * mm, 25 * mm, 45 * mm, 20 * mm], repeatRows=1)
    product_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#166534")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cccccc")),
        ("PADDING", (0, 0), (-1, -1), 5),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(product_table)
    document.build(story)
    buffer.seek(0)

    return send_file(
        buffer,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"KIYARA-Sales-Report-{start_date}-{end_date}.pdf"
    )


# ============================================================
# ADMIN ORDER MANAGEMENT
# ============================================================



def _send_order_cancellation_email(order_id, reason, admin_response=None):
    """Send the customer a cancellation confirmation with PDF attachment.

    This runs after the cancellation transaction commits. Email failures
    are logged and never undo a successfully approved cancellation.
    """
    try:
        pdf_bytes, order = _build_order_invoice_pdf(
            order_id,
            cancellation={
                "reason": reason,
                "admin_response": admin_response,
                "reviewed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
        )

        bridge_url = (os.getenv("KIYARA_EMAIL_WEB_APP_URL") or "").strip()
        bridge_token = (os.getenv("KIYARA_API_TOKEN") or "").strip()
        use_https_bridge = bool(bridge_url and bridge_token)

        if bool(bridge_url) != bool(bridge_token):
            raise RuntimeError("Cancellation email HTTPS bridge configuration is incomplete.")

        host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
        port = int(os.getenv("MAIL_PORT", "587"))
        username = (os.getenv("MAIL_USERNAME") or "").strip()
        password = (os.getenv("MAIL_PASSWORD") or "").strip()
        sender = (
            os.getenv("MAIL_DEFAULT_SENDER")
            or username
            or "kiyaratonemilk@gmail.com"
        ).strip()
        use_ssl = (
            os.getenv("MAIL_USE_SSL", "0").strip() == "1" or port == 465
        )

        if not use_https_bridge and not all([username, password, sender]):
            raise RuntimeError("Cancellation email SMTP configuration is incomplete.")

        customer_email = str(order.get("customer_email") or "").strip()
        if not customer_email:
            current_app.logger.error(
                "Cancellation email skipped: no customer email for order %s",
                order.get("order_number")
            )
            return

        order_number = str(order["order_number"])
        customer_name = (
            order.get("customer_name")
            or order.get("recipient_name")
            or "Customer"
        )

        message = EmailMessage()
        message["Subject"] = f"Order cancelled - {order_number} | KIYARA Dairy"
        message["From"] = sender
        message["To"] = customer_email

        body = (
            f"Dear {customer_name},\n\n"
            f"Your cancellation request for order {order_number} "
            "has been approved by KIYARA Dairy. Your order is now cancelled.\n\n"
            f"Order total: Rs. {order['total_amount']}\n"
            f"Payment method: {order.get('payment_method')}\n"
            f"Current payment status: {order.get('payment_status')}\n"
            f"Cancellation reason: {reason}\n"
        )

        if admin_response:
            body += f"Admin response: {admin_response}\n"

        body += (
            "\nYour cancellation confirmation PDF is attached.\n"
            "This email does not confirm that a payment refund has been processed. "
            "Any applicable refund will be communicated separately.\n\n"
            "Thank you,\nKIYARA Dairy"
        )

        message.set_content(body)
        message.add_attachment(
            pdf_bytes,
            maintype="application",
            subtype="pdf",
            filename=f"KIYARA-Cancellation-{order_number}.pdf"
        )

        if use_https_bridge:
            import base64

            body_part = message.get_body(preferencelist=("plain",))
            if body_part is None:
                raise RuntimeError("Cancellation email body is missing.")

            payload = {
                "token": bridge_token,
                "to": str(message["To"]),
                "subject": str(message["Subject"]),
                "body": body_part.get_content(),
            }

            for part in message.iter_attachments():
                filename = part.get_filename()
                attachment_bytes = part.get_payload(decode=True)

                if filename and attachment_bytes is not None:
                    payload["pdf_base64"] = base64.b64encode(
                        attachment_bytes
                    ).decode("ascii")
                    payload["pdf_filename"] = filename
                    break

            api_request = Request(
                bridge_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST"
            )

            with urlopen(api_request, timeout=45) as response:
                response_text = response.read().decode("utf-8")

            try:
                bridge_result = json.loads(response_text)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "Cancellation email bridge returned an invalid response."
                ) from exc

            if bridge_result.get("success") is not True:
                raise RuntimeError(
                    "Cancellation email bridge rejected the message: "
                    + str(bridge_result.get("error", "Unknown error"))
                )

            current_app.logger.info(
                "Cancellation email accepted by HTTPS bridge: order=%s",
                order_number
            )

        else:
            context = ssl.create_default_context()

            if use_ssl:
                with smtplib.SMTP_SSL(
                    host, port, context=context, timeout=25
                ) as server:
                    server.login(username, password)
                    refused = server.send_message(message)
            else:
                with smtplib.SMTP(host, port, timeout=25) as server:
                    server.ehlo()
                    server.starttls(context=context)
                    server.ehlo()
                    server.login(username, password)
                    refused = server.send_message(message)

            if refused:
                raise RuntimeError("SMTP refused the cancellation email recipient.")

            current_app.logger.info(
                "Cancellation email accepted by SMTP: order=%s",
                order_number
            )

    except Exception:
        current_app.logger.exception(
            "Cancellation email/PDF failed for order_id=%s",
            order_id
        )


@app.post("/admin/order-cancellations/<int:request_id>/review")
@admin_required
def admin_review_order_cancellation(request_id):
    decision = (request.form.get("decision") or "").strip().lower()
    admin_response = (request.form.get("admin_response") or "").strip()

    if decision not in {"approve", "reject"}:
        abort(400)

    if len(admin_response) > 1000:
        flash("Admin response must be 1000 characters or fewer.", "warning")
        return redirect(url_for("admin_orders"))

    db = get_db()
    refund_to_submit = None

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, order_id, user_id, reason, status
                FROM order_cancellation_requests
                WHERE id=%s
                FOR UPDATE
                """,
                (request_id,)
            )
            cancellation = cur.fetchone()

            if not cancellation:
                db.rollback()
                abort(404)

            if cancellation["status"] != "pending":
                db.rollback()
                flash("This cancellation request has already been reviewed.", "warning")
                return redirect(url_for("admin_orders"))

            cur.execute(
                """
                SELECT id, user_id, order_number, status,
                       payment_method, payment_status
                FROM orders
                WHERE id=%s
                FOR UPDATE
                """,
                (cancellation["order_id"],)
            )
            order = cur.fetchone()

            if not order:
                db.rollback()
                abort(404)

            if decision == "approve":
                if order["status"] in {"delivered", "cancelled", "refunded"}:
                    db.rollback()
                    flash(
                        "This order is already delivered or closed. "
                        "The cancellation request was not approved.",
                        "warning"
                    )
                    return redirect(url_for("admin_orders"))

                refund_to_submit = None

                if (
                    order["payment_method"] == "razorpay"
                    and order["payment_status"] == "paid"
                ):
                    cur.execute(
                        """
                        SELECT id, provider_payment_id, amount,
                               currency, status
                        FROM payments
                        WHERE order_id=%s
                          AND provider='razorpay'
                        ORDER BY id DESC
                        LIMIT 1
                        FOR UPDATE
                        """,
                        (order["id"],)
                    )
                    captured_payment = cur.fetchone()

                    if (
                        not captured_payment
                        or captured_payment["status"] != "captured"
                        or not captured_payment["provider_payment_id"]
                    ):
                        db.rollback()
                        flash(
                            "Captured Razorpay payment details could not be verified. "
                            "Cancellation approval was stopped for safety.",
                            "danger"
                        )
                        return redirect(url_for("admin_orders"))

                    refund_amount = Decimal(
                        str(captured_payment["amount"])
                    ).quantize(Decimal("0.01"))

                    if refund_amount <= Decimal("0.00"):
                        db.rollback()
                        flash(
                            "Invalid payment amount. Refund was not requested.",
                            "danger"
                        )
                        return redirect(url_for("admin_orders"))

                    cur.execute(
                        """
                        SELECT id, status
                        FROM razorpay_refunds
                        WHERE payment_id=%s
                        FOR UPDATE
                        """,
                        (captured_payment["id"],)
                    )
                    existing_refund = cur.fetchone()

                    if existing_refund:
                        db.rollback()
                        flash(
                            "A refund record already exists for this payment. "
                            "Please reconcile it before approving another refund.",
                            "warning"
                        )
                        return redirect(url_for("admin_orders"))

                    refund_key = uuid.uuid4().hex

                    cur.execute(
                        """
                        INSERT INTO razorpay_refunds
                        (
                            order_id, payment_id, requested_by,
                            requested_amount, currency, status,
                            idempotency_key, request_payload
                        )
                        VALUES (%s, %s, %s, %s, %s, 'requested', %s, %s)
                        """,
                        (
                            order["id"],
                            captured_payment["id"],
                            g.user["id"],
                            refund_amount,
                            captured_payment["currency"] or "INR",
                            refund_key,
                            json.dumps({
                                "amount_paise": int(refund_amount * 100),
                                "currency": captured_payment["currency"] or "INR"
                            })
                        )
                    )
                    refund_to_submit = cur.lastrowid


                if (
                    order["payment_method"] != "razorpay"
                    or order["payment_status"] == "paid"
                ):
                    cur.execute(
                        """
                        SELECT product_id, quantity
                        FROM order_items
                        WHERE order_id=%s AND product_id IS NOT NULL
                        """,
                        (order["id"],)
                    )
                    restore_items = cur.fetchall()

                    for item in restore_items:
                        cur.execute(
                            """
                            UPDATE products
                            SET stock_quantity = stock_quantity + %s
                            WHERE id=%s
                            """,
                            (item["quantity"], item["product_id"])
                        )

                        cur.execute(
                            """
                            INSERT INTO inventory_movements
                            (
                                product_id, user_id, movement_type,
                                quantity_change, stock_after,
                                reference_type, reference_id, note
                            )
                            SELECT
                                id, %s, 'return', %s, stock_quantity,
                                'order', %s, %s
                            FROM products
                            WHERE id=%s
                            """,
                            (
                                g.user["id"],
                                item["quantity"],
                                order["id"],
                                "Order cancellation approved by admin",
                                item["product_id"]
                            )
                        )

                cur.execute(
                    """
                    UPDATE orders
                    SET status='cancelled',
                        cancelled_at=NOW(),
                        admin_note=%s
                    WHERE id=%s
                    """,
                    (
                        admin_response or "Customer cancellation request approved.",
                        order["id"]
                    )
                )

                customer_message = (
                    "Your cancellation request for order "
                    + str(order["order_number"])
                    + " has been approved. The order is now cancelled. "
                    "Any applicable payment refund will be handled separately."
                )
                notification_title = "Order Cancellation Approved"
                new_request_status = "approved"

            else:
                customer_message = (
                    "Your cancellation request for order "
                    + str(order["order_number"])
                    + " has been rejected."
                )
                if admin_response:
                    customer_message += " Admin response: " + admin_response

                notification_title = "Order Cancellation Rejected"
                new_request_status = "rejected"

            cur.execute(
                """
                UPDATE order_cancellation_requests
                SET status=%s,
                    reviewed_by=%s,
                    reviewed_at=NOW(),
                    admin_response=%s
                WHERE id=%s AND status='pending'
                """,
                (
                    new_request_status,
                    g.user["id"],
                    admin_response or None,
                    request_id
                )
            )

            if cur.rowcount != 1:
                raise RuntimeError("Cancellation request review state changed unexpectedly.")

            cur.execute(
                """
                INSERT INTO notifications
                    (user_id, title, message, link_url)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    cancellation["user_id"],
                    notification_title,
                    customer_message,
                    url_for(
                        "my_order_detail",
                        order_id=order["id"]
                    )
                )
            )

        db.commit()

        if refund_to_submit is not None:
            refund_submitted = _submit_razorpay_refund(refund_to_submit)
            if not refund_submitted:
                current_app.logger.error(
                    "Refund submission needs reconciliation. Refund record ID: %s",
                    refund_to_submit
                )


        # Send the PDF email only after an approved cancellation is committed.
        # The helper catches its own errors; email failure cannot undo the order.
        if new_request_status == "approved":
            _send_order_cancellation_email(
                order["id"],
                cancellation["reason"],
                admin_response
            )

        flash(
            "Cancellation request " + new_request_status + " successfully.",
            "success"
        )

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Admin cancellation review failed for request %s", request_id
        )
        flash("Could not complete the cancellation review. Please refresh the orders page and verify the current request and order status before retrying.", "danger")

    return redirect(url_for("admin_orders"))


@app.get("/admin/orders/<int:order_id>")
@admin_required
def admin_order_detail(order_id):
    order = query_one(
        """SELECT o.*, u.full_name AS customer_name, u.email AS customer_email
           FROM orders o
           JOIN users u ON u.id=o.user_id
           WHERE o.id=%s""",
        (order_id,)
    )
    if not order:
        abort(404)

    items = query_all(
        "SELECT * FROM order_items WHERE order_id=%s ORDER BY id",
        (order_id,)
    ) or []

    combo_rows = query_all(
        """SELECT id, offer_title, discount_type, discount_value,
                  combo_subtotal, discount_amount
           FROM order_combo_discounts
           WHERE order_id=%s ORDER BY id""",
        (order_id,)
    ) or []

    for combo in combo_rows:
        combo["items"] = query_all(
            """SELECT product_name, quantity, unit_price
               FROM order_combo_discount_items
               WHERE order_combo_discount_id=%s ORDER BY id""",
            (combo["id"],)
        ) or []

    combo_savings, special_discounts, special_savings = (
        _get_order_discount_breakdown(order_id)
    )

    coupon = None
    if order.get("coupon_id"):
        coupon = query_one(
            "SELECT code, discount_type, discount_value FROM coupons WHERE id=%s",
            (order["coupon_id"],)
        )

    cancellation_request = query_one(
        """SELECT id, reason, status, requested_at, reviewed_at, admin_response
           FROM order_cancellation_requests
           WHERE order_id=%s ORDER BY id DESC LIMIT 1""",
        (order_id,)
    )

    return render_template(
        "admin/order_details.html",
        order=order,
        items=items,
        combo_rows=combo_rows,
        combo_savings=combo_savings,
        special_discounts=special_discounts,
        special_savings=special_savings,
        coupon=coupon,
        cancellation_request=cancellation_request
    )


@app.get("/admin/orders/<int:order_id>/invoice")
@admin_required
def admin_order_invoice(order_id):
    try:
        pdf_bytes, order = _build_order_invoice_pdf(order_id)
    except ValueError:
        abort(404)

    return send_file(
        BytesIO(pdf_bytes),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"KIYARA-Invoice-{order['order_number']}.pdf"
    )


@app.get("/admin/orders")
@admin_required
def admin_orders():
    status = request.args.get("status", "").strip()
    payment_status = request.args.get("payment_status", "").strip()
    payment_method = request.args.get("payment_method", "").strip()

    allowed_statuses = {
        "pending", "confirmed", "processing", "packed",
        "out_for_delivery", "delivered", "cancelled", "refunded"
    }
    allowed_payment_statuses = {"pending", "paid", "failed", "refunded"}
    allowed_payment_methods = {"cod", "razorpay", "other"}

    if status not in allowed_statuses:
        status = ""
    if payment_status not in allowed_payment_statuses:
        payment_status = ""
    if payment_method not in allowed_payment_methods:
        payment_method = ""

    sql = """
        SELECT
            o.*,
            u.full_name,
            u.email,
            (
                SELECT p.amount FROM payments p
                WHERE p.order_id=o.id AND p.provider='cod'
                  AND p.status='captured'
                ORDER BY p.id DESC LIMIT 1
            ) AS cash_received_amount,
            (
                SELECT p.paid_at FROM payments p
                WHERE p.order_id=o.id AND p.provider='cod'
                  AND p.status='captured'
                ORDER BY p.id DESC LIMIT 1
            ) AS cash_received_at,
            (
                SELECT p.id FROM payments p
                WHERE p.order_id=o.id AND p.provider='razorpay'
                ORDER BY p.id DESC LIMIT 1
            ) AS razorpay_latest_payment_id,
            (
                SELECT p.status FROM payments p
                WHERE p.order_id=o.id AND p.provider='razorpay'
                ORDER BY p.id DESC LIMIT 1
            ) AS razorpay_latest_payment_status,
            (
                SELECT p.provider_payment_id FROM payments p
                WHERE p.order_id=o.id AND p.provider='razorpay'
                ORDER BY p.id DESC LIMIT 1
            ) AS razorpay_latest_provider_payment_id,
            (
                SELECT c.verified_at FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_verified_at,
            (
                SELECT c.sent_at FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_sent_at,
            (
                SELECT c.expires_at FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_expires_at,
            (
                SELECT c.attempts FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_attempts,
            (
                SELECT c.customer_email FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_customer_email,
            (
                SELECT c.payment_id FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_confirmation_payment_id,
            (
                SELECT CASE
                    WHEN c.otp_hash IS NOT NULL
                     AND c.expires_at > UTC_TIMESTAMP()
                     AND c.attempts < 5
                    THEN 1 ELSE 0
                END
                FROM razorpay_delivery_confirmations c
                WHERE c.order_id=o.id LIMIT 1
            ) AS razorpay_delivery_otp_active
        FROM orders o
        JOIN users u ON u.id=o.user_id
    """
    conditions = []
    params = []
    if status:
        conditions.append("o.status=%s")
        params.append(status)
    if payment_status:
        conditions.append("o.payment_status=%s")
        params.append(payment_status)
    if payment_method:
        conditions.append("o.payment_method=%s")
        params.append(payment_method)

    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY o.placed_at DESC LIMIT 250"

    rows = query_all(sql, tuple(params))

    cancellation_requests = query_all(
        """
        SELECT
            r.id,
            r.order_id,
            r.user_id,
            r.reason,
            r.status,
            r.requested_at,
            r.reviewed_at,
            r.admin_response,
            o.order_number,
            o.status AS order_status,
            o.payment_method,
            o.payment_status,
            o.total_amount,
            u.full_name,
            u.email
        FROM order_cancellation_requests r
        JOIN orders o ON o.id = r.order_id
        JOIN users u ON u.id = r.user_id
        ORDER BY
            CASE r.status
                WHEN 'pending' THEN 0
                WHEN 'approved' THEN 1
                ELSE 2
            END,
            r.requested_at DESC
        LIMIT 250
        """
    )

    otp_state = session.get("cash_collection_otp") or {}
    cash_otp_order_id = (
        otp_state.get("order_id")
        if otp_state.get("admin_id") == g.user["id"]
        else None
    )
    return render_template(
        "admin/orders.html",
        orders=rows,
        selected_status=status,
        selected_payment_status=payment_status,
        selected_payment_method=payment_method,
        cash_otp_order_id=cash_otp_order_id,
        cancellation_requests=cancellation_requests
    )


@app.post("/admin/orders/<int:order_id>/status")
@admin_required
def admin_update_order_status(order_id):
    new_status = request.form.get("status", "").strip()

    allowed = {
        "pending",
        "confirmed",
        "processing",
        "packed",
        "out_for_delivery",
        "delivered",
        "cancelled"
    }

    if new_status not in allowed:
        abort(400)

    order = query_one(
        """
        SELECT
            id,
            user_id,
            order_number,
            status,
            payment_method,
            payment_status
        FROM orders
        WHERE id=%s
        """,
        (order_id,)
    )

    if not order:
        abort(404)

    # Allow the admin to move directly to any later fulfilment stage.
    # Earlier stages and repeated stages are not allowed.
    fulfilment_order = [
        "pending",
        "confirmed",
        "processing",
        "packed",
        "out_for_delivery",
        "delivered",
    ]
    current_status = order["status"]
    is_terminal_action = new_status == "cancelled"

    if not is_terminal_action:
        try:
            current_index = fulfilment_order.index(current_status)
            requested_index = fulfilment_order.index(new_status)
        except ValueError:
            current_index = -1
            requested_index = -1

        if requested_index <= current_index or current_index < 0:
            flash(
                "Choose a later delivery stage. Earlier or repeated stages are not allowed.",
                "warning"
            )
            return redirect(url_for("admin_orders"))

    if current_status in {"cancelled", "refunded"}:
        flash(
            "Cancelled or refunded orders are closed and cannot be changed again.",
            "warning"
        )
        return redirect(url_for("admin_orders"))

    db = get_db()
    refund_to_submit = None
    refund_submitted = None

    try:
        with db.cursor() as cur:

            # Lock and re-read order to prevent duplicate cancellation.
            cur.execute(
                """
                SELECT id, user_id, order_number, status,
                       payment_method, payment_status
                FROM orders
                WHERE id=%s
                FOR UPDATE
                """,
                (order_id,)
            )
            order = cur.fetchone()

            if not order:
                db.rollback()
                flash("Order no longer exists.", "danger")
                return redirect(url_for("admin_orders"))

            if order["status"] in {"cancelled", "refunded", "delivered"}:
                db.rollback()
                flash(
                    "Delivered, cancelled or refunded orders cannot be cancelled again.",
                    "warning"
                )
                return redirect(url_for("admin_orders"))

            # Revalidate fulfilment transition using the freshly locked order.
            if new_status != "cancelled":
                try:
                    locked_current_index = fulfilment_order.index(order["status"])
                    locked_requested_index = fulfilment_order.index(new_status)
                except ValueError:
                    locked_current_index = -1
                    locked_requested_index = -1

                if (
                    locked_current_index < 0
                    or locked_requested_index <= locked_current_index
                ):
                    db.rollback()
                    flash(
                        "Order status changed. Refresh and choose a later delivery stage.",
                        "warning"
                    )
                    return redirect(url_for("admin_orders"))

            # Verify captured Razorpay payment before recording full refund.
            if (
                new_status == "cancelled"
                and order["payment_method"] == "razorpay"
                and order["payment_status"] == "paid"
            ):
                cur.execute(
                    """
                    SELECT id, provider_payment_id, amount,
                           currency, status
                    FROM payments
                    WHERE order_id=%s
                      AND provider='razorpay'
                    ORDER BY id DESC
                    LIMIT 1
                    FOR UPDATE
                    """,
                    (order_id,)
                )
                payment = cur.fetchone()

                if (
                    not payment
                    or payment["status"] != "captured"
                    or not payment["provider_payment_id"]
                ):
                    db.rollback()
                    flash(
                        "Captured Razorpay payment could not be verified. "
                        "Cancellation stopped for safety.",
                        "danger"
                    )
                    return redirect(url_for("admin_orders"))

                refund_amount = Decimal(
                    str(payment["amount"])
                ).quantize(Decimal("0.01"))

                if refund_amount <= Decimal("0.00"):
                    db.rollback()
                    flash("Invalid payment amount. Cancellation stopped.", "danger")
                    return redirect(url_for("admin_orders"))

                cur.execute(
                    """
                    SELECT id, status
                    FROM razorpay_refunds
                    WHERE payment_id=%s
                    FOR UPDATE
                    """,
                    (payment["id"],)
                )
                if cur.fetchone():
                    db.rollback()
                    flash(
                        "A refund record already exists. Reconcile it before "
                        "another cancellation or refund.",
                        "warning"
                    )
                    return redirect(url_for("admin_orders"))

                currency = payment["currency"] or "INR"
                refund_key = uuid.uuid4().hex

                cur.execute(
                    """
                    INSERT INTO razorpay_refunds
                    (
                        order_id, payment_id, requested_by,
                        requested_amount, currency, status,
                        idempotency_key, request_payload
                    )
                    VALUES (%s, %s, %s, %s, %s, 'requested', %s, %s)
                    """,
                    (
                        order_id,
                        payment["id"],
                        g.user["id"],
                        refund_amount,
                        currency,
                        refund_key,
                        json.dumps({
                            "amount_paise": int(refund_amount * 100),
                            "currency": currency
                        })
                    )
                )
                refund_to_submit = cur.lastrowid

            if refund_to_submit is not None:
                customer_notification_message = (
                    f"Order {order['order_number']} has been cancelled. "
                    "A full Razorpay refund request has been recorded. "
                    "Completion will be confirmed after gateway processing."
                )
            else:
                customer_notification_message = (
                    f"Order {order['order_number']} is now "
                    f"{new_status.replace('_', ' ')}."
                )

            # Restore stock when an eligible order is cancelled/refunded.
            if (
                new_status == "cancelled"
                and order["status"] not in {"cancelled", "refunded"}
                and (
                    order["payment_method"] != "razorpay"
                    or order["payment_status"] == "paid"
                )
            ):
                cur.execute(
                    """
                    SELECT product_id, quantity
                    FROM order_items
                    WHERE order_id=%s
                      AND product_id IS NOT NULL
                    """,
                    (order_id,)
                )

                restore_items = cur.fetchall()

                for restore in restore_items:
                    cur.execute(
                        """
                        UPDATE products
                        SET stock_quantity = stock_quantity + %s
                        WHERE id = %s
                        """,
                        (
                            restore["quantity"],
                            restore["product_id"]
                        )
                    )

                    cur.execute(
                        """
                        INSERT INTO inventory_movements
                        (
                            product_id,
                            user_id,
                            movement_type,
                            quantity_change,
                            stock_after,
                            reference_type,
                            reference_id,
                            note
                        )
                        SELECT
                            id,
                            %s,
                            'return',
                            %s,
                            stock_quantity,
                            'order',
                            %s,
                            %s
                        FROM products
                        WHERE id=%s
                        """,
                        (
                            g.user["id"],
                            restore["quantity"],
                            order_id,
                            "Order cancelled/refunded by admin",
                            restore["product_id"]
                        )
                    )

            # Update order status.
            cur.execute(
                """
                UPDATE orders
                SET
                    status=%s,
                    payment_status=CASE
                        WHEN %s='refunded' THEN 'refunded'
                        ELSE payment_status
                    END,
                    delivered_at=CASE
                        WHEN %s='delivered' THEN NOW()
                        ELSE delivered_at
                    END,
                    cancelled_at=CASE
                        WHEN %s='cancelled' THEN NOW()
                        ELSE cancelled_at
                    END,
                    admin_note=%s
                WHERE id=%s
                """,
                (
                    new_status,
                    new_status,
                    new_status,
                    new_status,
                    request.form.get("admin_note", "").strip() or None,
                    order_id
                )
            )

            # Create customer notification.
            cur.execute(
                """
                INSERT INTO notifications
                (user_id, title, message, link_url)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    order["user_id"],
                    "Order status updated",
                    customer_notification_message,
                    url_for("my_order_detail", order_id=order_id)
                )
            )

        db.commit()

        # Submit refund only after the order transaction commits.
        # Never let a refund submission exception undo or misreport
        # an order cancellation that has already committed.
        if refund_to_submit is not None:
            try:
                refund_submitted = _submit_razorpay_refund(
                    refund_to_submit
                )
            except Exception:
                refund_submitted = False
                current_app.logger.exception(
                    "Unexpected Razorpay refund submission error. "
                    "Order cancellation is already committed. "
                    "Refund record ID: %s",
                    refund_to_submit
                )

            if not refund_submitted:
                current_app.logger.error(
                    "Admin cancellation refund needs reconciliation. "
                    "Refund record ID: %s",
                    refund_to_submit
                )

    except Exception:
        db.rollback()

        current_app.logger.exception(
            "Admin order status update failed"
        )

        flash(
            "Could not update the order. Please try again.",
            "danger"
        )

        return redirect(url_for("admin_orders"))

    # Send detailed email with PDF invoice after successful commit.
    email_sent = False
    try:
        customer = query_one(
            """
            SELECT email, full_name
            FROM users
            WHERE id=%s
            """,
            (order["user_id"],)
        )

        if customer and customer.get("email"):
            customer_email = customer["email"].strip()
            customer_name = customer.get("full_name") or "Customer"

            invoice_pdf, invoice_order = _build_order_invoice_pdf(order_id)
            order_number = invoice_order["order_number"]
            readable_status = new_status.replace("_", " ").title()

            payment_method = str(
                invoice_order.get("payment_method") or "Not available"
            ).upper()
            payment_status = str(
                invoice_order.get("payment_status") or "Pending"
            ).upper()

            subtotal = Decimal(str(invoice_order.get("subtotal") or 0))
            delivery_charge = Decimal(
                str(invoice_order.get("delivery_charge") or 0)
            )
            discount_amount = Decimal(
                str(invoice_order.get("discount_amount") or 0)
            )
            total_amount = Decimal(
                str(invoice_order.get("total_amount") or 0)
            )

            invoice_items = query_all(
                """
                SELECT product_name, quantity, unit_label,
                       unit_price, line_total
                FROM order_items
                WHERE order_id=%s
                ORDER BY id
                """,
                (order_id,)
            )

            product_lines = []
            for item in invoice_items:
                product_lines.append(
                    f"- {item.get('product_name') or 'Product'} | "
                    f"Quantity: {item.get('quantity') or 0} "
                    f"{item.get('unit_label') or ''} | "
                    f"Unit Price: Rs. "
                    f"{Decimal(str(item['unit_price'])):.2f} | "
                    f"Total: Rs. "
                    f"{Decimal(str(item['line_total'])):.2f}"
                )

            products_text = (
                "\n".join(product_lines)
                if product_lines
                else "Product details are available in the attached invoice."
            )

            email_body = (
                f"Hello {customer_name},\n\n"
                f"Your KIYARA Dairy order has been updated.\n\n"
                f"ORDER DETAILS\n"
                f"----------------------------------------\n"
                f"Order Number: {order_number}\n"
                f"Order Date: {invoice_order.get('placed_at') or 'Not available'}\n"
                f"Order Status: {readable_status}\n"
                f"Payment Method: {payment_method}\n"
                f"Payment Status: {payment_status}\n\n"
                f"PRODUCT DETAILS\n"
                f"----------------------------------------\n"
                f"{products_text}\n\n"
                f"PRICE SUMMARY\n"
                f"----------------------------------------\n"
                f"Subtotal: Rs. {subtotal:.2f}\n"
                f"Delivery Charge: Rs. {delivery_charge:.2f}\n"
                f"Discount: Rs. {discount_amount:.2f}\n"
                f"Grand Total: Rs. {total_amount:.2f}\n\n"
                f"Your detailed PDF invoice is attached to this email.\n"
                f"Please keep it for your records.\n\n"
                f"You can log in to KIYARA Dairy to track your order.\n\n"
                f"Thank you for choosing KIYARA Dairy!\n"
                f"KIYARA Dairy Team"
            )

            if refund_to_submit is not None:
                if refund_submitted:
                    email_body += (
                        "\n\nRAZORPAY REFUND\n"
                        "Your full refund request has been submitted to Razorpay. "
                        "Bank credit follows after gateway processing. "
                        "Completion will be confirmed after gateway confirmation."
                    )
                else:
                    email_body += (
                        "\n\nRAZORPAY REFUND\n"
                        "Your order is cancelled and the full refund request "
                        "has been recorded. Gateway confirmation needs review. "
                        "Please contact KIYARA support for assistance."
                    )

            email_message = EmailMessage()
            email_message["Subject"] = (
                f"KIYARA Dairy - Order {order_number} - {readable_status}"
            )

            sender = (
                os.getenv("MAIL_DEFAULT_SENDER")
                or os.getenv("MAIL_USERNAME")
                or "kiyaratonemilk@gmail.com"
            ).strip()

            email_message["From"] = sender
            email_message["To"] = customer_email

            business_email = "kiyaratonemilk@gmail.com"
            if customer_email.lower() != business_email.lower():
                email_message["Cc"] = business_email

            email_message.set_content(email_body)
            email_message.add_attachment(
                invoice_pdf,
                maintype="application",
                subtype="pdf",
                filename=f"KIYARA-Invoice-{order_number}.pdf"
            )

            bridge_url = (
                os.getenv("KIYARA_EMAIL_WEB_APP_URL") or ""
            ).strip()
            bridge_token = (
                os.getenv("KIYARA_API_TOKEN") or ""
            ).strip()

            if bool(bridge_url) != bool(bridge_token):
                raise RuntimeError(
                    "KIYARA HTTPS email bridge configuration is incomplete."
                )

            if bridge_url and bridge_token:
                import base64

                body_part = email_message.get_body(
                    preferencelist=("plain",)
                )
                if body_part is None:
                    raise RuntimeError("Order email body is missing.")

                payload = {
                    "token": bridge_token,
                    "to": customer_email,
                    "subject": str(email_message["Subject"]),
                    "body": body_part.get_content(),
                }

                if email_message.get("Cc"):
                    payload["cc"] = str(email_message["Cc"])

                for part in email_message.iter_attachments():
                    filename = part.get_filename()
                    attachment_bytes = part.get_payload(decode=True)

                    if filename and attachment_bytes is not None:
                        payload["pdf_base64"] = base64.b64encode(
                            attachment_bytes
                        ).decode("ascii")
                        payload["pdf_filename"] = filename
                        break

                if "pdf_base64" not in payload:
                    raise RuntimeError(
                        "Order invoice PDF attachment is missing."
                    )

                api_request = Request(
                    bridge_url,
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST"
                )

                with urlopen(api_request, timeout=45) as response:
                    response_text = response.read().decode("utf-8")

                try:
                    bridge_result = json.loads(response_text)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(
                        "Order email bridge returned an invalid response."
                    ) from exc

                if bridge_result.get("success") is not True:
                    raise RuntimeError(
                        "Order email bridge rejected the message: "
                        + str(bridge_result.get("error", "Unknown error"))
                    )

                email_sent = True
                current_app.logger.info(
                    "Order status email with PDF accepted by HTTPS bridge: "
                    "order=%s status=%s",
                    order_number,
                    new_status
                )

            else:
                host = (
                    os.getenv("MAIL_SERVER") or "smtp.gmail.com"
                ).strip()
                port = int(os.getenv("MAIL_PORT", "587"))
                username = (os.getenv("MAIL_USERNAME") or "").strip()
                password = (os.getenv("MAIL_PASSWORD") or "").strip()
                use_ssl = (
                    os.getenv("MAIL_USE_SSL", "0").strip() == "1"
                    or port == 465
                )

                if not all([username, password, sender]):
                    raise RuntimeError(
                        "SMTP settings are incomplete; order email not sent."
                    )

                context = ssl.create_default_context()

                if use_ssl:
                    with smtplib.SMTP_SSL(
                        host, port, context=context, timeout=25
                    ) as server:
                        server.login(username, password)
                        refused = server.send_message(email_message)
                else:
                    with smtplib.SMTP(
                        host, port, timeout=25
                    ) as server:
                        server.ehlo()
                        server.starttls(context=context)
                        server.ehlo()
                        server.login(username, password)
                        refused = server.send_message(email_message)

                if refused:
                    raise RuntimeError(
                        "SMTP refused one or more order email recipients."
                    )

                email_sent = True
                current_app.logger.info(
                    "Order status email with PDF accepted by SMTP: "
                    "order=%s status=%s",
                    order_number,
                    new_status
                )

        else:
            raise RuntimeError(
                "Customer email missing for order "
                + str(order["order_number"])
            )

    except Exception:
        current_app.logger.exception(
            "Order status email or invoice failed for order %s",
            order["order_number"]
        )

    if email_sent:
        flash(
            "Order status updated. Customer email with PDF invoice "
            "was accepted by the email service.",
            "success"
        )
    else:
        flash(
            "Order status updated, but customer email/PDF could not be sent. "
            "Please check server logs.",
            "warning"
        )

    if refund_to_submit is not None and not refund_submitted:
        flash(
            "Order cancelled, but Razorpay refund needs reconciliation. "
            "Do not retry until gateway status is checked.",
            "warning"
        )

    return redirect(url_for("admin_orders"))


def _send_cod_cash_otp_email(email, customer_name, order_number, otp):
    """Send COD cash verification OTP using HTTPS bridge or local SMTP."""
    bridge_url = (os.getenv("KIYARA_EMAIL_WEB_APP_URL") or "").strip()
    bridge_token = (os.getenv("KIYARA_API_TOKEN") or "").strip()

    if bool(bridge_url) != bool(bridge_token):
        raise RuntimeError(
            "KIYARA HTTPS email bridge configuration is incomplete."
        )

    message = EmailMessage()
    message["Subject"] = f"KIYARA Dairy - Cash payment OTP for {order_number}"
    message["To"] = email
    message.set_content(
        f"Hello {customer_name or 'Customer'},\n\n"
        f"Your verification code for confirming cash received for order "
        f"{order_number} is: {otp}\n\n"
        "This code expires in 5 minutes and can be used only once. "
        "Do not share this code with anyone.\n\nKIYARA Dairy"
    )

    if bridge_url and bridge_token:
        payload = {
            "token": bridge_token,
            "to": str(email),
            "subject": str(message["Subject"]),
            "body": message.get_content(),
        }

        api_request = Request(
            bridge_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with urlopen(api_request, timeout=45) as response:
            response_text = response.read().decode("utf-8")

        try:
            result = json.loads(response_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "Email bridge returned an unexpected response."
            ) from exc

        if result.get("success") is not True:
            raise RuntimeError(
                "Email bridge rejected COD OTP: "
                + str(result.get("error", "Unknown error"))
            )

        current_app.logger.info(
            "COD cash OTP email accepted by HTTPS bridge: order=%s",
            order_number
        )
        return

    # SMTP fallback for local environments without the HTTPS bridge.
    host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
    port = int(os.getenv("MAIL_PORT", "587"))
    username = (os.getenv("MAIL_USERNAME") or "").strip()
    password = (os.getenv("MAIL_PASSWORD") or "").strip()
    sender = (os.getenv("MAIL_DEFAULT_SENDER") or username).strip()
    use_ssl = os.getenv("MAIL_USE_SSL", "0").strip() == "1" or port == 465

    if not all([username, password, sender]):
        raise RuntimeError("SMTP settings are incomplete; cash OTP email cannot be sent.")

    message["From"] = sender
    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=25) as server:
            server.login(username, password)
            refused = server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=25) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            refused = server.send_message(message)

    if refused:
        raise RuntimeError("SMTP refused the customer cash OTP email.")


def _cash_otp_hash(order_id, admin_id, email, otp):
    secret = app.config["SECRET_KEY"]
    payload = f"cod-cash:{order_id}:{admin_id}:{email.lower()}:{otp}".encode("utf-8")
    return hmac.new(str(secret).encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _send_cod_cash_receipt_email(order_id):
    """Send COD cash receipt and updated PDF invoice through HTTPS bridge."""
    pdf_bytes, order = _build_order_invoice_pdf(order_id)
    email = str(order.get("customer_email") or "").strip()
    if not email:
        raise RuntimeError(
            "Customer email is missing; cash receipt email was not sent."
        )

    host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
    port = int(os.getenv("MAIL_PORT", "587"))
    username = (os.getenv("MAIL_USERNAME") or "").strip()
    password = (os.getenv("MAIL_PASSWORD") or "").strip()
    bridge_url = (os.getenv("KIYARA_EMAIL_WEB_APP_URL") or "").strip()
    bridge_token = (os.getenv("KIYARA_API_TOKEN") or "").strip()
    sender = (
        os.getenv("MAIL_DEFAULT_SENDER") or username
        or "kiyaratonemilk@gmail.com"
    ).strip()
    use_ssl = (
        os.getenv("MAIL_USE_SSL", "0").strip() == "1" or port == 465
    )
    use_https_bridge = bool(bridge_url and bridge_token)

    if bool(bridge_url) != bool(bridge_token):
        raise RuntimeError(
            "KIYARA HTTPS email bridge configuration is incomplete."
        )

    if not use_https_bridge and not all([username, password, sender]):
        raise RuntimeError(
            "SMTP settings are incomplete; cash receipt email cannot be sent."
        )

    order_number = str(order["order_number"])
    message = EmailMessage()
    message["Subject"] = (
        f"Cash payment received - KIYARA Dairy order {order_number}"
    )
    message["From"] = sender
    message["To"] = email
    message.set_content(
        f"Hello {order.get('customer_name') or 'Customer'},\n\n"
        f"We have confirmed receipt of your COD cash payment for order "
        f"{order_number}.\n"
        f"Amount received: Rs. "
        f"{Decimal(str(order['total_amount'])):.2f}\n"
        "Your updated PDF invoice is attached.\n\n"
        "Thank you for choosing KIYARA Dairy!"
    )
    message.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=f"KIYARA-Cash-Receipt-{order_number}.pdf"
    )

    if use_https_bridge:
        body_part = message.get_body(preferencelist=("plain",))
        if body_part is None:
            raise RuntimeError("Email plain-text body is missing.")

        payload = {
            "token": bridge_token,
            "to": email,
            "subject": str(message["Subject"]),
            "body": body_part.get_content(),
        }

        for part in message.iter_attachments():
            filename = part.get_filename()
            attachment_bytes = part.get_payload(decode=True)
            if filename and attachment_bytes is not None:
                import base64
                payload["pdf_base64"] = base64.b64encode(
                    attachment_bytes
                ).decode("ascii")
                payload["pdf_filename"] = filename
                break

        if "pdf_base64" not in payload:
            raise RuntimeError("Cash receipt PDF attachment is missing.")

        api_request = Request(
            bridge_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with urlopen(api_request, timeout=45) as response:
            response_text = response.read().decode("utf-8")

        try:
            result = json.loads(response_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "Email bridge returned an unexpected response."
            ) from exc

        if result.get("success") is not True:
            raise RuntimeError(
                "Email bridge rejected the cash receipt: "
                + str(result.get("error", "Unknown error"))
            )

        current_app.logger.info(
            "COD cash receipt with PDF accepted by HTTPS bridge: order=%s",
            order_number
        )
        return

    context = ssl.create_default_context()
    if use_ssl:
        with smtplib.SMTP_SSL(
            host, port, context=context, timeout=25
        ) as server:
            server.login(username, password)
            refused = server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=25) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            refused = server.send_message(message)

    if refused:
        raise RuntimeError("SMTP refused the customer cash receipt email.")

    current_app.logger.info(
        "COD cash receipt with PDF accepted by SMTP: order=%s",
        order_number
    )


@app.post("/admin/orders/<int:order_id>/request-cod-otp")
@admin_required
def admin_request_cod_otp(order_id):
    order = query_one(
        """
        SELECT o.id, o.order_number, o.status, o.payment_method,
               o.payment_status, u.email, u.full_name
        FROM orders o
        JOIN users u ON u.id=o.user_id
        WHERE o.id=%s
        """,
        (order_id,)
    )
    if not order:
        abort(404)

    if (
        order["payment_method"] != "cod"
        or order["status"] != "delivered"
        or order["payment_status"] != "pending"
    ):
        flash("OTP is available only for delivered COD orders with pending payment.", "warning")
        return redirect(url_for("admin_orders"))

    email = str(order.get("email") or "").strip()
    if not email:
        flash("This customer has no registered email address. Cash OTP cannot be sent.", "danger")
        return redirect(url_for("admin_orders"))

    secret_key = str(app.config.get("SECRET_KEY") or "")
    if not secret_key or secret_key == "CHANGE-THIS-SECRET-KEY-BEFORE-DEPLOYMENT":
        flash("Set a private, permanent SECRET_KEY in your .env before using cash OTP.", "danger")
        return redirect(url_for("admin_orders"))

    now = int(datetime.utcnow().timestamp())
    existing = session.get("cash_collection_otp") or {}
    if (
        existing.get("order_id") == order_id
        and existing.get("admin_id") == g.user["id"]
        and now - int(existing.get("sent_at", 0)) < 60
    ):
        flash("Please wait 60 seconds before requesting another OTP for this order.", "warning")
        return redirect(url_for("admin_orders"))

    otp = f"{secrets.randbelow(1000000):06d}"
    try:
        _send_cod_cash_otp_email(email, order.get("full_name"), order["order_number"], otp)
    except Exception:
        current_app.logger.exception("COD cash OTP email failed for order %s", order_id)
        flash("Could not send OTP to the customer's registered email. Payment was not changed.", "danger")
        return redirect(url_for("admin_orders"))

    session["cash_collection_otp"] = {
        "order_id": int(order_id),
        "admin_id": int(g.user["id"]),
        "email": email.lower(),
        "otp_hash": _cash_otp_hash(order_id, g.user["id"], email, otp),
        "expires_at": now + 300,
        "sent_at": now,
        "attempts": 0
    }
    session.modified = True
    flash(f"5-minute verification OTP sent to the customer's registered email ({email}).", "success")
    return redirect(url_for("admin_orders"))


@app.post("/admin/orders/<int:order_id>/verify-cod-otp")
@admin_required
def admin_verify_cod_otp(order_id):
    pending = session.get("cash_collection_otp") or {}
    now = int(datetime.utcnow().timestamp())

    if (
        pending.get("order_id") != order_id
        or pending.get("admin_id") != g.user["id"]
        or now > int(pending.get("expires_at", 0))
    ):
        session.pop("cash_collection_otp", None)
        flash("OTP is missing or expired. Request a new cash verification OTP.", "warning")
        return redirect(url_for("admin_orders"))

    otp = (request.form.get("otp") or "").strip()
    if not re.fullmatch(r"\d{6}", otp):
        flash("Enter the 6-digit OTP.", "warning")
        return redirect(url_for("admin_orders"))

    expected_hash = pending.get("otp_hash", "")
    actual_hash = _cash_otp_hash(
        order_id, g.user["id"], pending.get("email", ""), otp
    )
    if not hmac.compare_digest(expected_hash, actual_hash):
        pending["attempts"] = int(pending.get("attempts", 0)) + 1
        if pending["attempts"] >= 5:
            session.pop("cash_collection_otp", None)
            flash("Too many incorrect OTP attempts. Request a new OTP.", "danger")
        else:
            session["cash_collection_otp"] = pending
            session.modified = True
            flash(f"Incorrect OTP. {5 - pending['attempts']} attempts remaining.", "danger")
        return redirect(url_for("admin_orders"))

    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, order_number, status, payment_method,
                       payment_status, total_amount
                FROM orders
                WHERE id=%s
                FOR UPDATE
                """,
                (order_id,)
            )
            order = cur.fetchone()
            if not order:
                abort(404)
            if (
                order["payment_method"] != "cod"
                or order["status"] != "delivered"
                or order["payment_status"] != "pending"
            ):
                raise ValueError("Order is no longer eligible for COD cash collection.")

            cur.execute(
                """
                SELECT id, status FROM payments
                WHERE order_id=%s AND provider='cod'
                ORDER BY id DESC LIMIT 1 FOR UPDATE
                """,
                (order_id,)
            )
            payment = cur.fetchone()
            if payment and payment["status"] in {"failed", "refunded"}:
                raise ValueError("The COD payment record cannot be collected.")

            if payment:
                cur.execute(
                    """
                    UPDATE payments
                    SET status='captured', amount=%s,
                        paid_at=NOW(), updated_at=NOW()
                    WHERE id=%s
                    """,
                    (order["total_amount"], payment["id"])
                )
            else:
                cur.execute(
                    """
                    INSERT INTO payments
                        (order_id, provider, amount, currency, status,
                         paid_at, created_at, updated_at)
                    VALUES (%s, 'cod', %s, 'INR', 'captured', NOW(), NOW(), NOW())
                    """,
                    (order_id, order["total_amount"])
                )

            cur.execute(
                """
                UPDATE orders
                SET payment_status='paid', updated_at=NOW()
                WHERE id=%s AND payment_status='pending'
                """,
                (order_id,)
            )
            if cur.rowcount != 1:
                raise RuntimeError("Order payment state changed while verifying OTP.")

            cur.execute(
                """
                INSERT INTO notifications (user_id, title, message, link_url)
                VALUES (%s, %s, %s, %s)
                """,
                (
                    order["user_id"],
                    "COD payment received",
                    f"Cash payment of Rs. {order['total_amount']} received for order {order['order_number']}.",
                    url_for("my_order_detail", order_id=order_id)
                )
            )
        db.commit()
    except Exception as exc:
        db.rollback()
        session.pop("cash_collection_otp", None)
        current_app.logger.exception("COD OTP verification/payment update failed for order %s", order_id)
        flash(str(exc) if isinstance(exc, ValueError) else "Could not confirm cash payment. Please check the order.", "danger")
        return redirect(url_for("admin_orders"))

    session.pop("cash_collection_otp", None)
    session.modified = True

    # Payment is committed. Email failure must not reverse the recorded cash.
    try:
        _send_cod_cash_receipt_email(order_id)
        flash(
            f"OTP verified. Cash payment for {order['order_number']} is marked PAID. Customer receipt email with PDF was sent.",
            "success"
        )
    except Exception:
        current_app.logger.exception("COD cash receipt email failed after payment commit for order %s", order_id)
        flash(
            f"Cash payment for {order['order_number']} is marked PAID, but the receipt email could not be sent. Check server logs.",
            "warning"
        )

    return redirect(url_for("admin_orders"))




# ============================================================
# RAZORPAY CUSTOMER DELIVERY CONFIRMATION
# Separate from COD cash OTP and birthday-gift handover OTP.
# ============================================================

def _razorpay_delivery_otp_hash(order_id, payment_id, user_id, email, otp):
    secret = str(app.config.get("SECRET_KEY") or "")
    payload = (
        f"razorpay-delivery:{order_id}:{payment_id}:"
        f"{user_id}:{email.strip().lower()}:{otp}"
    ).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _send_razorpay_delivery_email(email, subject, body):
    bridge_url = (os.getenv("KIYARA_EMAIL_WEB_APP_URL") or "").strip()
    bridge_token = (os.getenv("KIYARA_API_TOKEN") or "").strip()

    if bool(bridge_url) != bool(bridge_token):
        raise RuntimeError("KIYARA HTTPS email bridge configuration is incomplete.")

    message = EmailMessage()
    message["Subject"] = subject
    message["To"] = email
    message.set_content(body)

    if bridge_url and bridge_token:
        payload = {
            "token": bridge_token,
            "to": str(email),
            "subject": str(subject),
            "body": message.get_content(),
        }
        api_request = Request(
            bridge_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(api_request, timeout=45) as response:
            response_text = response.read().decode("utf-8")

        try:
            result = json.loads(response_text)
        except json.JSONDecodeError as exc:
            raise RuntimeError("Email bridge returned an unexpected response.") from exc

        if result.get("success") is not True:
            raise RuntimeError(
                "Email bridge rejected delivery confirmation email: "
                + str(result.get("error", "Unknown error"))
            )
        return

    host = (os.getenv("MAIL_SERVER") or "smtp.gmail.com").strip()
    port = int(os.getenv("MAIL_PORT", "587"))
    username = (os.getenv("MAIL_USERNAME") or "").strip()
    password = (os.getenv("MAIL_PASSWORD") or "").strip()
    sender = (os.getenv("MAIL_DEFAULT_SENDER") or username).strip()
    use_ssl = os.getenv("MAIL_USE_SSL", "0").strip() == "1" or port == 465

    if not all([username, password, sender]):
        raise RuntimeError("SMTP settings are incomplete; delivery email cannot be sent.")

    message["From"] = sender
    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=25) as server:
            server.login(username, password)
            refused = server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=25) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            refused = server.send_message(message)

    if refused:
        raise RuntimeError("SMTP refused the customer delivery email.")


def _razorpay_delivery_eligible(order, payment):
    return bool(
        order
        and payment
        and order.get("payment_method") == "razorpay"
        and order.get("payment_status") == "paid"
        and order.get("status") == "delivered"
        and payment.get("status") == "captured"
        and str(payment.get("provider_payment_id") or "").strip()
    )


def admin_request_razorpay_delivery_otp(order_id):
    db = None
    email = None
    otp_hash = None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    secret = str(app.config.get("SECRET_KEY") or "")

    if not secret or secret == "CHANGE-THIS-SECRET-KEY-BEFORE-DEPLOYMENT":
        flash("Configure a private permanent SECRET_KEY before using delivery OTP.", "danger")
        return redirect(url_for("admin_orders"))

    try:
        db = get_db()

        with db.cursor() as cur:
            cur.execute(
                """
                SELECT o.id, o.user_id, o.order_number, o.status,
                       o.payment_method, o.payment_status,
                       u.email, u.full_name
                FROM orders o
                JOIN users u ON u.id=o.user_id
                WHERE o.id=%s
                FOR UPDATE
                """,
                (order_id,)
            )
            order = cur.fetchone()

            if not order:
                raise LookupError("Order not found.")

            cur.execute(
                """
                SELECT id, provider_payment_id, status
                FROM payments
                WHERE order_id=%s AND provider='razorpay'
                ORDER BY id DESC LIMIT 1
                FOR UPDATE
                """,
                (order_id,)
            )
            payment = cur.fetchone()

            if not _razorpay_delivery_eligible(order, payment):
                raise ValueError(
                    "Delivery OTP is available only for delivered, paid Razorpay orders "
                    "with a latest captured payment and payment ID."
                )

            email = str(order.get("email") or "").strip()
            if not email:
                raise ValueError("Customer registered email is missing.")

            cur.execute(
                """
                SELECT id, otp_hash, sent_at, expires_at, attempts, verified_at
                FROM razorpay_delivery_confirmations
                WHERE order_id=%s
                FOR UPDATE
                """,
                (order_id,)
            )
            confirmation = cur.fetchone()

            if confirmation and confirmation.get("verified_at"):
                raise ValueError("Customer delivery confirmation is already completed.")

            if confirmation and confirmation.get("sent_at"):
                elapsed = (now - confirmation["sent_at"]).total_seconds()
                if elapsed < 60:
                    raise ValueError(
                        "Please wait 60 seconds before requesting another delivery OTP."
                    )

            otp = f"{secrets.randbelow(1000000):06d}"
            otp_hash = _razorpay_delivery_otp_hash(
                order_id, payment["id"], order["user_id"], email, otp
            )
            expires_at = now + timedelta(minutes=5)

            if confirmation:
                cur.execute(
                    """
                    UPDATE razorpay_delivery_confirmations
                    SET payment_id=%s, user_id=%s, requested_by=%s,
                        customer_email=%s, otp_hash=%s, expires_at=%s,
                        sent_at=%s, attempts=0, updated_at=NOW()
                    WHERE id=%s AND verified_at IS NULL
                    """,
                    (
                        payment["id"], order["user_id"], g.user["id"],
                        email, otp_hash, expires_at, now, confirmation["id"]
                    )
                )
                if cur.rowcount != 1:
                    raise RuntimeError("Delivery OTP record changed unexpectedly.")
            else:
                cur.execute(
                    """
                    INSERT INTO razorpay_delivery_confirmations
                        (order_id, payment_id, user_id, requested_by,
                         customer_email, otp_hash, expires_at, sent_at, attempts)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 0)
                    """,
                    (
                        order_id, payment["id"], order["user_id"], g.user["id"],
                        email, otp_hash, expires_at, now
                    )
                )

        # CRITICAL: Save the OTP before attempting email delivery.
        # If this commit fails, the email function is never called.
        db.commit()

        try:
            email_result = _send_razorpay_delivery_email(
                email,
                f"KIYARA Dairy - Delivery confirmation OTP for {order['order_number']}",
                (
                    f"Hello {order.get('full_name') or 'Customer'},\n\n"
                    f"Your delivery confirmation OTP for order "
                    f"{order['order_number']} is: {otp}\n\n"
                    "This OTP expires in 5 minutes and can be used only once. "
                    "Share it with the KIYARA admin only after receiving your order.\n\n"
                    "KIYARA Dairy"
                )
            )

            if email_result is False:
                raise RuntimeError("Delivery OTP email service reported failure.")

        except Exception:
            # Invalidate only the OTP generated by this request.
            # Do not clear a newer OTP if another request has replaced it.
            try:
                with db.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE razorpay_delivery_confirmations
                        SET otp_hash=NULL, expires_at=NULL, sent_at=NULL,
                            updated_at=NOW()
                        WHERE order_id=%s AND otp_hash=%s
                          AND verified_at IS NULL
                        """,
                        (order_id, otp_hash)
                    )
                db.commit()
            except Exception:
                try:
                    db.rollback()
                except Exception:
                    pass
                current_app.logger.exception(
                    "Could not invalidate unsent Razorpay delivery OTP for order %s",
                    order_id
                )
            raise RuntimeError("Delivery OTP email could not be sent.")

    except LookupError:
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
        abort(404)

    except Exception as exc:
        if db is not None:
            try:
                db.rollback()
            except Exception:
                current_app.logger.exception(
                    "Rollback failed for Razorpay delivery OTP request, order %s",
                    order_id
                )

        current_app.logger.exception(
            "Razorpay delivery OTP request failed for order %s", order_id
        )

        flash(
            str(exc) if isinstance(exc, ValueError)
            else "Could not send delivery OTP. Please check the email service and try again.",
            "danger"
        )
        return redirect(url_for("admin_orders"))

    flash(
        f"Delivery OTP sent to the customer's registered email ({email}). "
        "It expires in 5 minutes.",
        "success"
    )
    return redirect(url_for("admin_orders"))


def admin_verify_razorpay_delivery_otp(order_id):
    otp = (request.form.get("otp") or "").strip()

    if not re.fullmatch(r"\d{6}", otp):
        flash("Enter the 6-digit delivery OTP.", "warning")
        return redirect(url_for("admin_orders"))

    secret = str(app.config.get("SECRET_KEY") or "")
    if not secret or secret == "CHANGE-THIS-SECRET-KEY-BEFORE-DEPLOYMENT":
        flash("Delivery OTP verification requires a permanent SECRET_KEY.", "danger")
        return redirect(url_for("admin_orders"))

    db = get_db()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    order = None
    customer_email = None
    verified = False

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT o.id, o.user_id, o.order_number, o.status,
                       o.payment_method, o.payment_status, u.email
                FROM orders o
                JOIN users u ON u.id=o.user_id
                WHERE o.id=%s
                FOR UPDATE
                """,
                (order_id,)
            )
            order = cur.fetchone()
            if not order:
                raise LookupError("Order not found.")

            cur.execute(
                """
                SELECT id, provider_payment_id, status
                FROM payments
                WHERE order_id=%s AND provider='razorpay'
                ORDER BY id DESC LIMIT 1
                FOR UPDATE
                """,
                (order_id,)
            )
            payment = cur.fetchone()

            if not _razorpay_delivery_eligible(order, payment):
                raise ValueError("Order or captured Razorpay payment is no longer eligible.")

            cur.execute(
                """
                SELECT id, payment_id, user_id, customer_email,
                       otp_hash, expires_at, attempts, verified_at
                FROM razorpay_delivery_confirmations
                WHERE order_id=%s
                FOR UPDATE
                """,
                (order_id,)
            )
            confirmation = cur.fetchone()

            if not confirmation or not confirmation.get("otp_hash"):
                raise ValueError("No active delivery OTP exists. Request a new OTP.")

            if confirmation.get("verified_at"):
                raise ValueError("Customer delivery confirmation is already completed.")

            current_customer_email = str(order.get("email") or "").strip().lower()
            confirmation_email = str(
                confirmation.get("customer_email") or ""
            ).strip().lower()

            if (
                not current_customer_email
                or current_customer_email != confirmation_email
            ):
                raise ValueError(
                    "Customer registered email changed. Request a fresh OTP."
                )

            if (
                confirmation["payment_id"] != payment["id"]
                or confirmation["user_id"] != order["user_id"]
            ):
                raise ValueError("Payment or customer details changed. Request a new OTP.")

            if confirmation["expires_at"] <= now:
                cur.execute(
                    """
                    UPDATE razorpay_delivery_confirmations
                    SET otp_hash=NULL, expires_at=NULL, updated_at=NOW()
                    WHERE id=%s AND verified_at IS NULL
                    """,
                    (confirmation["id"],)
                )
                db.commit()
                raise ValueError("Delivery OTP expired. Request a new OTP.")

            if int(confirmation["attempts"]) >= 5:
                raise ValueError("Maximum OTP attempts reached. Request a new OTP.")

            expected_hash = _razorpay_delivery_otp_hash(
                order_id, payment["id"], order["user_id"],
                confirmation["customer_email"], otp
            )

            if not hmac.compare_digest(confirmation["otp_hash"], expected_hash):
                next_attempts = int(confirmation["attempts"]) + 1
                cur.execute(
                    """
                    UPDATE razorpay_delivery_confirmations
                    SET attempts=%s,
                        otp_hash=IF(%s >= 5, NULL, otp_hash),
                        expires_at=IF(%s >= 5, NULL, expires_at),
                        updated_at=NOW()
                    WHERE id=%s AND verified_at IS NULL
                    """,
                    (
                        next_attempts, next_attempts, next_attempts,
                        confirmation["id"]
                    )
                )
                db.commit()
                remaining = max(0, 5 - next_attempts)
                raise ValueError(
                    "Incorrect OTP. "
                    + (
                        "Maximum attempts reached; request a new OTP."
                        if remaining == 0
                        else f"{remaining} attempts remaining."
                    )
                )

            customer_email = confirmation["customer_email"]
            cur.execute(
                """
                UPDATE razorpay_delivery_confirmations
                SET verified_at=%s, verified_by=%s,
                    otp_hash=NULL, expires_at=NULL, updated_at=NOW()
                WHERE id=%s AND verified_at IS NULL AND otp_hash=%s
                """,
                (
                    now, g.user["id"], confirmation["id"],
                    confirmation["otp_hash"]
                )
            )
            if cur.rowcount != 1:
                raise RuntimeError("Delivery confirmation was already processed.")

        db.commit()
        verified = True

    except LookupError:
        db.rollback()
        abort(404)
    except Exception as exc:
        if not verified:
            # A prior wrong-attempt/expiry commit is already durable.
            # Rollback here is harmless after that commit.
            db.rollback()
        current_app.logger.warning(
            "Razorpay delivery OTP verification rejected for order %s: %s",
            order_id, exc
        )
        flash(
            str(exc) if isinstance(exc, ValueError)
            else "Could not verify delivery OTP. Please try again.",
            "danger"
        )
        return redirect(url_for("admin_orders"))

    # The permanent confirmation is committed. Email failure cannot undo it.
    try:
        _send_razorpay_delivery_email(
            customer_email,
            f"KIYARA Dairy - Delivery confirmed for {order['order_number']}",
            (
                f"Hello Customer,\n\n"
                f"Your receipt of order {order['order_number']} has been "
                "confirmed successfully through the KIYARA delivery OTP.\n\n"
                "Thank you for choosing KIYARA Dairy."
            )
        )
        flash(
            f"Customer delivery confirmed for {order['order_number']}. "
            "Confirmation email sent.",
            "success"
        )
    except Exception:
        current_app.logger.exception(
            "Razorpay delivery confirmation email failed for order %s",
            order_id
        )
        flash(
            f"Customer delivery confirmed for {order['order_number']}, "
            "but the confirmation email could not be sent. Check server logs.",
            "warning"
        )

    return redirect(url_for("admin_orders"))


@app.post("/admin/orders/<int:order_id>/request-razorpay-delivery-otp")
@admin_required
def admin_request_razorpay_delivery_otp_route(order_id):
    return admin_request_razorpay_delivery_otp(order_id)


@app.post("/admin/orders/<int:order_id>/verify-razorpay-delivery-otp")
@admin_required
def admin_verify_razorpay_delivery_otp_route(order_id):
    return admin_verify_razorpay_delivery_otp(order_id)



@app.route("/admin/offers", methods=["GET", "POST"])
@admin_required
def admin_offers():
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        offer_type = request.form.get("offer_type", "special")
        discount_type = request.form.get("discount_type", "percentage")
        image_upload = request.files.get("image_file")
        image_url = None
        try:
            discount_value = Decimal(request.form.get("discount_value", "0"))
        except InvalidOperation:
            discount_value = Decimal("0")

        selected_ids = request.form.getlist("product_ids")
        selected_products = []
        try:
            if offer_type in {"combo", "special"}:
                for raw_id in selected_ids:
                    product_id = int(raw_id)
                    if offer_type == "combo":
                        quantity = int(request.form.get(f"quantity_{product_id}", "1"))
                        if quantity < 1 or quantity > 99:
                            raise ValueError("Each combo product quantity must be between 1 and 99.")
                    else:
                        quantity = 1
                    selected_products.append((product_id, quantity))

                selected_product_ids = [x[0] for x in selected_products]
                if len(selected_product_ids) != len(set(selected_product_ids)):
                    raise ValueError("Do not select the same product more than once.")
                if offer_type == "combo" and len(selected_products) < 2:
                    raise ValueError("Select at least two different active products for a combo offer.")
                if offer_type == "special" and len(selected_products) < 1:
                    raise ValueError("Select at least one active product for a special offer.")
        except (TypeError, ValueError) as exc:
            flash(str(exc) or "Please select valid offer products.", "danger")
            return redirect(url_for("admin_offers"))

        if image_url and not (image_url.startswith("https://") or image_url.startswith("http://") or image_url.startswith("/static/")):
            flash("Use an HTTPS image URL or a /static/ image path.", "danger")
            return redirect(url_for("admin_offers"))

        if (not title or offer_type not in {"combo", "special"}
                or discount_type not in {"percentage", "fixed"}
                or discount_value <= 0
                or (discount_type == "percentage" and discount_value > 100)
                or (image_url and len(image_url) > 500)):
            flash("Enter valid offer details.", "danger")
            return redirect(url_for("admin_offers"))

        db = get_db()
        try:
            with db.cursor() as cur:
                if selected_products:
                    placeholders = ",".join(["%s"] * len(selected_products))
                    cur.execute(
                        f"SELECT id FROM products WHERE is_active=1 AND id IN ({placeholders})",
                        tuple(x[0] for x in selected_products)
                    )
                    found = {int(x["id"]) for x in cur.fetchall()}
                    if found != {x[0] for x in selected_products}:
                        raise ValueError("One or more selected products are inactive or unavailable.")
                if image_upload and image_upload.filename:
                    image_url = save_image(image_upload, "offers")

                cur.execute(
                    """INSERT INTO offers
                       (title,description,offer_type,discount_type,discount_value,image_url,
                        starts_at,ends_at,is_active,created_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,1,%s)""",
                    (title, description or None, offer_type, discount_type, discount_value,
                     image_url, request.form.get("starts_at") or None,
                     request.form.get("ends_at") or None, g.user["id"])
                )
                offer_id = cur.lastrowid
                for product_id, quantity in selected_products:
                    cur.execute(
                        "INSERT INTO offer_items (offer_id,product_id,quantity) VALUES (%s,%s,%s)",
                        (offer_id, product_id, quantity)
                    )
            db.commit()
            flash("Combo offer published successfully." if offer_type == "combo" else "Special offer published successfully.", "success")
        except ValueError as exc:
            db.rollback()
            flash(str(exc), "danger")
        except Exception:
            db.rollback()
            current_app.logger.exception("Admin offer creation failed")
            flash("Offer could not be saved. Please check the details and try again.", "danger")
        return redirect(url_for("admin_offers"))

    rows = query_all("SELECT * FROM offers ORDER BY created_at DESC")
    for offer in rows:
        offer["items"] = query_all(
            """SELECT oi.quantity,p.name,p.price,p.unit_label
               FROM offer_items oi JOIN products p ON p.id=oi.product_id
               WHERE oi.offer_id=%s ORDER BY p.name""", (offer["id"],)
        )
    products = query_all(
        """SELECT id,name,price,unit_label,image_url,stock_quantity
           FROM products WHERE is_active=1 ORDER BY name"""
    )
    return render_template("admin/offers.html", offers=rows, products=products)



@app.route("/admin/coupons", methods=["GET", "POST"])
@admin_required
def admin_coupons():
    if request.method == "POST":
        code = request.form.get("code", "").strip().upper()
        discount_type = request.form.get("discount_type", "percentage")
        campaign_type = request.form.get("campaign_type", "general")
        auto_apply = request.form.get("auto_apply") == "1"

        try:
            discount_value = Decimal(
                request.form.get("discount_value", "0").strip()
            )
            min_order = Decimal(
                request.form.get("min_order_amount", "0").strip()
            )

            max_discount_raw = request.form.get(
                "max_discount", ""
            ).strip()
            max_discount = (
                Decimal(max_discount_raw)
                if max_discount_raw else None
            )

            usage_raw = request.form.get("usage_limit", "").strip()
            usage_limit = int(usage_raw) if usage_raw else None

            starts_raw = request.form.get("starts_at", "").strip()
            ends_raw = request.form.get("ends_at", "").strip()

            starts_at = (
                datetime.strptime(starts_raw, "%Y-%m-%dT%H:%M")
                if starts_raw else None
            )
            ends_at = (
                datetime.strptime(ends_raw, "%Y-%m-%dT%H:%M")
                if ends_raw else None
            )

            if not discount_value.is_finite() or not min_order.is_finite():
                raise ValueError("Invalid numeric values.")

            if max_discount is not None and not max_discount.is_finite():
                raise ValueError("Invalid maximum discount.")

        except (InvalidOperation, ValueError, TypeError):
            flash("Enter valid discount, amount, usage and date values.", "danger")
            return redirect(url_for("admin_coupons"))

        valid_campaigns = {
            "general",
            "first_purchase",
            "cart_slab",
            "wednesday"
        }

        invalid = (
            not re.fullmatch(r"[A-Z0-9_-]{3,40}", code)
            or discount_type not in {"percentage", "fixed"}
            or campaign_type not in valid_campaigns
            or discount_value <= 0
            or min_order < 0
            or (discount_type == "percentage" and discount_value > 100)
            or (max_discount is not None and max_discount <= 0)
            or (usage_limit is not None and usage_limit < 1)
            or (starts_at and ends_at and ends_at <= starts_at)
        )

        if invalid:
            flash("Enter valid coupon details and date range.", "danger")
            return redirect(url_for("admin_coupons"))

        # General coupons remain manually entered.
        if campaign_type == "general":
            auto_apply = False

        try:
            execute(
                """
                INSERT INTO coupons (
                    code,
                    campaign_type,
                    auto_apply,
                    discount_type,
                    discount_value,
                    min_order_amount,
                    max_discount,
                    usage_limit,
                    starts_at,
                    ends_at,
                    created_by
                )
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                (
                    code,
                    campaign_type,
                    1 if auto_apply else 0,
                    discount_type,
                    discount_value,
                    min_order,
                    max_discount,
                    usage_limit,
                    starts_at,
                    ends_at,
                    g.user["id"]
                )
            )
            flash("Coupon created successfully.", "success")

        except pymysql.err.IntegrityError:
            flash("That coupon code already exists.", "warning")

        except Exception:
            current_app.logger.exception("Coupon creation failed.")
            flash("Could not create coupon. Please check the application log.", "danger")

        return redirect(url_for("admin_coupons"))

    rows = query_all(
        "SELECT * FROM coupons ORDER BY created_at DESC"
    )

    return render_template(
        "admin/coupons.html",
        coupons=rows
    )



@app.post("/admin/coupons/<int:coupon_id>/toggle")
@admin_required
def admin_toggle_coupon(coupon_id):
    execute("UPDATE coupons SET is_active=IF(is_active=1,0,1) WHERE id=%s", (coupon_id,))
    flash("Coupon visibility updated.", "success")
    return redirect(url_for("admin_coupons"))


@app.route("/admin/coupons/<int:coupon_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_coupon(coupon_id):
    coupon = query_one(
        "SELECT * FROM coupons WHERE id=%s",
        (coupon_id,)
    )

    if not coupon:
        flash("Coupon not found.", "danger")
        return redirect(url_for("admin_coupons"))

    if request.method == "POST":
        code = request.form.get("code", "").strip().upper()
        discount_type = request.form.get("discount_type", "percentage")
        campaign_type = request.form.get("campaign_type", "general")
        auto_apply = request.form.get("auto_apply") == "1"

        try:
            discount_value = Decimal(
                request.form.get("discount_value", "0").strip()
            )
            min_order = Decimal(
                request.form.get("min_order_amount", "0").strip()
            )

            max_raw = request.form.get("max_discount", "").strip()
            max_discount = Decimal(max_raw) if max_raw else None

            usage_raw = request.form.get("usage_limit", "").strip()
            usage_limit = int(usage_raw) if usage_raw else None

            starts_raw = request.form.get("starts_at", "").strip()
            ends_raw = request.form.get("ends_at", "").strip()

            starts_at = (
                datetime.strptime(starts_raw, "%Y-%m-%dT%H:%M")
                if starts_raw else None
            )
            ends_at = (
                datetime.strptime(ends_raw, "%Y-%m-%dT%H:%M")
                if ends_raw else None
            )

            numbers = [discount_value, min_order]
            if max_discount is not None:
                numbers.append(max_discount)

            if not all(value.is_finite() for value in numbers):
                raise ValueError("Invalid numeric value.")

        except (InvalidOperation, ValueError, TypeError):
            flash("Please enter valid coupon values and dates.", "danger")
            return redirect(url_for("admin_edit_coupon", coupon_id=coupon_id))

        valid_campaigns = {
            "general", "first_purchase", "cart_slab", "wednesday"
        }

        invalid = (
            not re.fullmatch(r"[A-Z0-9_-]{3,40}", code)
            or discount_type not in {"percentage", "fixed"}
            or campaign_type not in valid_campaigns
            or discount_value <= 0
            or min_order < 0
            or (discount_type == "percentage" and discount_value > 100)
            or (max_discount is not None and max_discount <= 0)
            or (usage_limit is not None and usage_limit < 1)
            or (usage_limit is not None and usage_limit < int(coupon["used_count"]))
            or (starts_at and ends_at and ends_at <= starts_at)
        )

        if invalid:
            flash("Invalid coupon details. Check values, dates and usage limit.", "danger")
            return redirect(url_for("admin_edit_coupon", coupon_id=coupon_id))

        if campaign_type == "general":
            auto_apply = False

        try:
            execute(
                """
                UPDATE coupons
                SET code=%s,
                    campaign_type=%s,
                    auto_apply=%s,
                    discount_type=%s,
                    discount_value=%s,
                    min_order_amount=%s,
                    max_discount=%s,
                    usage_limit=%s,
                    starts_at=%s,
                    ends_at=%s
                WHERE id=%s
                """,
                (
                    code,
                    campaign_type,
                    1 if auto_apply else 0,
                    discount_type,
                    discount_value,
                    min_order,
                    max_discount,
                    usage_limit,
                    starts_at,
                    ends_at,
                    coupon_id
                )
            )
            flash("Coupon updated successfully.", "success")

        except pymysql.err.IntegrityError:
            flash("This coupon code is already used by another coupon.", "warning")

        except Exception:
            current_app.logger.exception("Coupon update failed.")
            flash("Could not update coupon. Check application logs.", "danger")

        return redirect(url_for("admin_coupons"))

    return render_template(
        "admin/edit_coupon.html",
        coupon=coupon
    )


@app.post("/admin/coupons/<int:coupon_id>/delete")
@admin_required
def admin_delete_coupon(coupon_id):
    coupon = query_one(
        "SELECT id, code, used_count FROM coupons WHERE id=%s",
        (coupon_id,)
    )

    if not coupon:
        flash("Coupon not found.", "danger")
        return redirect(url_for("admin_coupons"))

    order_usage = query_one(
        "SELECT COUNT(*) AS total FROM orders WHERE coupon_id=%s",
        (coupon_id,)
    )

    if int(coupon["used_count"]) > 0 or int(order_usage["total"]) > 0:
        flash(
            "This coupon has already been used or linked to orders. "
            "Disable it instead of deleting it.",
            "warning"
        )
        return redirect(url_for("admin_coupons"))

    try:
        execute(
            "DELETE FROM coupons WHERE id=%s",
            (coupon_id,)
        )
        flash("Coupon deleted successfully.", "success")

    except Exception:
        current_app.logger.exception("Coupon deletion failed.")
        flash("Could not delete coupon. It may be linked to existing records.", "danger")

    return redirect(url_for("admin_coupons"))

@app.route("/admin/offers/<int:offer_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_offer(offer_id):
    offer = query_one("SELECT * FROM offers WHERE id=%s", (offer_id,))
    if not offer:
        flash("Offer not found.", "danger")
        return redirect(url_for("admin_offers"))

    if request.method == "POST":
        title = request.form.get("title", "").strip()
        description = request.form.get("description", "").strip()
        offer_type = request.form.get("offer_type", "special")
        discount_type = request.form.get("discount_type", "percentage")
        image_upload = request.files.get("image_file")
        image_url = offer.get("image_url")
        starts_raw = request.form.get("starts_at", "").strip()
        ends_raw = request.form.get("ends_at", "").strip()

        try:
            discount_value = Decimal(request.form.get("discount_value", "0"))
            starts_at = datetime.strptime(starts_raw, "%Y-%m-%dT%H:%M") if starts_raw else None
            ends_at = datetime.strptime(ends_raw, "%Y-%m-%dT%H:%M") if ends_raw else None

            if starts_at and ends_at and ends_at <= starts_at:
                raise ValueError("End date must be later than start date.")

            if (not title or offer_type not in {"combo", "special"}
                    or discount_type not in {"percentage", "fixed"}
                    or discount_value <= 0
                    or (discount_type == "percentage" and discount_value > 100)):
                raise ValueError("Enter valid offer details.")

            selected_products = []
            selected_ids = request.form.getlist("product_ids")

            for raw_id in selected_ids:
                product_id = int(raw_id)

                if offer_type == "combo":
                    quantity = int(request.form.get(f"quantity_{product_id}", "1"))
                    if quantity < 1 or quantity > 99:
                        raise ValueError("Each combo product quantity must be between 1 and 99.")
                else:
                    # Special offers use quantity 1 as a product-selection marker.
                    quantity = 1

                selected_products.append((product_id, quantity))

            selected_product_ids = [x[0] for x in selected_products]

            if len(selected_product_ids) != len(set(selected_product_ids)):
                raise ValueError("A product can only be selected once.")

            if offer_type == "combo" and len(selected_products) < 2:
                raise ValueError("Select at least two different active products for a combo offer.")

            if offer_type == "special" and len(selected_products) < 1:
                raise ValueError("Select at least one active product for a special offer.")

        except (InvalidOperation, ValueError) as exc:
            flash(str(exc) or "Enter valid offer details.", "danger")
            return redirect(url_for("admin_edit_offer", offer_id=offer_id))

        db = get_db()
        try:
            with db.cursor() as cur:
                cur.execute("SELECT id FROM offers WHERE id=%s FOR UPDATE", (offer_id,))
                if not cur.fetchone():
                    raise ValueError("Offer no longer exists.")

                if selected_products:
                    placeholders = ",".join(["%s"] * len(selected_products))
                    cur.execute(
                        f"SELECT id FROM products WHERE is_active=1 AND id IN ({placeholders}) FOR UPDATE",
                        tuple(x[0] for x in selected_products)
                    )
                    found = {int(row["id"]) for row in cur.fetchall()}
                    if found != {x[0] for x in selected_products}:
                        raise ValueError("One or more selected products are inactive or unavailable.")

                # Remove old combo application records. Their cart products remain
                # as ordinary cart items and will no longer receive the old discount.
                cur.execute(
                    "DELETE FROM cart_combo_applications WHERE offer_id=%s",
                    (offer_id,)
                )

                if image_upload and image_upload.filename:
                    image_url = save_image(image_upload, "offers")

                cur.execute(
                    """UPDATE offers
                       SET title=%s, description=%s, offer_type=%s,
                           discount_type=%s, discount_value=%s, image_url=%s,
                           starts_at=%s, ends_at=%s
                       WHERE id=%s""",
                    (
                        title, description or None, offer_type,
                        discount_type, discount_value, image_url,
                        starts_at, ends_at, offer_id
                    )
                )

                cur.execute("DELETE FROM offer_items WHERE offer_id=%s", (offer_id,))

                for product_id, quantity in selected_products:
                    cur.execute(
                        """INSERT INTO offer_items (offer_id, product_id, quantity)
                           VALUES (%s, %s, %s)""",
                        (offer_id, product_id, quantity)
                    )

            db.commit()
            flash("Offer updated successfully. Previous cart combo discounts were cleared; cart products were retained.", "success")
            return redirect(url_for("admin_offers"))

        except ValueError as exc:
            db.rollback()
            flash(str(exc), "danger")
        except Exception:
            db.rollback()
            current_app.logger.exception("Admin offer update failed for offer %s", offer_id)
            flash("Offer could not be updated. No changes were saved.", "danger")

        return redirect(url_for("admin_edit_offer", offer_id=offer_id))

    products = query_all(
        """SELECT id, name, price, unit_label, image_url, stock_quantity
           FROM products WHERE is_active=1 ORDER BY name"""
    )
    selected_rows = query_all(
        "SELECT product_id, quantity FROM offer_items WHERE offer_id=%s",
        (offer_id,)
    )
    selected_quantities = {
        int(row["product_id"]): int(row["quantity"])
        for row in selected_rows
    }

    return render_template(
        "admin/edit_offer.html",
        offer=offer,
        products=products,
        selected_quantities=selected_quantities
    )


@app.post("/admin/offers/<int:offer_id>/archive")
@admin_required
def admin_archive_offer(offer_id):
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE offers
                   SET archived_at=NOW(), is_active=0
                   WHERE id=%s AND archived_at IS NULL""",
                (offer_id,)
            )
            changed = cur.rowcount
        db.commit()

        if changed:
            flash("Offer archived. It is hidden from customers and its combo discount is disabled.", "success")
        else:
            flash("Offer was not found or is already archived.", "warning")

    except Exception:
        db.rollback()
        current_app.logger.exception("Offer archive failed for offer %s", offer_id)
        flash("Offer could not be archived. Please try again.", "danger")

    return redirect(url_for("admin_offers"))
@app.post("/admin/offers/<int:offer_id>/restore")
@admin_required
def admin_restore_offer(offer_id):
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE offers
                   SET archived_at=NULL, is_active=1
                   WHERE id=%s AND archived_at IS NOT NULL""",
                (offer_id,)
            )
            changed = cur.rowcount
        db.commit()

        if changed:
            flash("Offer restored and published. Check its validity dates before expecting it to appear to customers.", "success")
        else:
            flash("Archived offer was not found.", "warning")

    except Exception:
        db.rollback()
        current_app.logger.exception("Offer restore failed for offer %s", offer_id)
        flash("Offer could not be restored. Please try again.", "danger")

    return redirect(url_for("admin_offers"))
@app.post("/admin/offers/<int:offer_id>/toggle")
@admin_required
def admin_toggle_offer(offer_id):
    db = get_db()
    try:
        with db.cursor() as cur:
            cur.execute(
                """UPDATE offers
                   SET is_active=IF(is_active=1,0,1)
                   WHERE id=%s AND archived_at IS NULL""",
                (offer_id,)
            )
            changed = cur.rowcount
        db.commit()

        if changed:
            flash("Offer visibility updated.", "success")
        else:
            flash("Archived offer cannot be published using the visibility toggle. Restore it first.", "warning")

    except Exception:
        db.rollback()
        current_app.logger.exception("Offer visibility update failed for offer %s", offer_id)
        flash("Offer visibility could not be updated. Please try again.", "danger")

    return redirect(url_for("admin_offers"))
@app.route("/admin/products", methods=["GET", "POST"])
@admin_required
def admin_products():
    categories = query_all(
        "SELECT id, name FROM categories WHERE is_active=1 ORDER BY name"
    )

    if request.method == "POST":
        try:
            data = validate_product_form()
            image_file = request.files.get("image")
            video_file = request.files.get("video")
            image_url = save_image(image_file, "products") if image_file and image_file.filename else None
            video_url = save_product_video(video_file)

            slug = make_slug(data["name"])
            if query_one("SELECT id FROM products WHERE slug=%s", (slug,)):
                slug = f"{slug}-{uuid.uuid4().hex[:6]}"

            db = get_db()
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO products
                        (category_id, name, slug, description, benefits, price,
                         unit_label, package_type, package_quantity,
                         package_measure, stock_quantity, image_url, video_url,
                         is_active)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)
                    """,
                    (
                        data["category_id"], data["name"], slug,
                        data["description"], data["benefits"], data["price"],
                        data["unit_label"], data["package_type"],
                        data["package_quantity"], data["package_measure"],
                        data["stock"], image_url, video_url
                    )
                )
                product_id = cur.lastrowid
                replace_product_ingredients(product_id, data["ingredients"])
            db.commit()
            flash("Product created successfully.", "success")
            return redirect(url_for("admin_products"))

        except (InvalidOperation, ValueError) as exc:
            get_db().rollback()
            flash(str(exc) or "Please check the product details.", "danger")
        except Exception:
            get_db().rollback()
            app.logger.exception("Admin product creation failed")
            flash("Could not save product. Check the server log for details.", "danger")

    product_rows = query_all(
        """
        SELECT p.*, c.name AS category_name
        FROM products p
        JOIN categories c ON c.id=p.category_id
        ORDER BY p.created_at DESC
        """
    )
    return render_template(
        "admin/products.html",
        products=product_rows,
        categories=categories
    )


@app.route("/admin/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def edit_product(product_id):
    product = query_one("SELECT * FROM products WHERE id=%s", (product_id,))
    if not product:
        abort(404)

    categories = query_all(
        "SELECT id, name FROM categories WHERE is_active=1 ORDER BY name"
    )
    ingredients = query_all(
        """
        SELECT ingredient_name, quantity, unit
        FROM product_ingredients
        WHERE product_id=%s
        ORDER BY display_order, id
        """,
        (product_id,)
    )

    if request.method == "POST":
        try:
            data = validate_product_form()
            image_file = request.files.get("image")
            video_file = request.files.get("video")
            image_url = (
                save_image(image_file, "products")
                if image_file and image_file.filename else product["image_url"]
            )
            video_url = (
                save_product_video(video_file)
                if video_file and video_file.filename else product["video_url"]
            )

            slug = product["slug"]
            if data["name"] != product["name"]:
                slug = make_slug(data["name"])
                if query_one(
                    "SELECT id FROM products WHERE slug=%s AND id<>%s",
                    (slug, product_id)
                ):
                    slug = f"{slug}-{uuid.uuid4().hex[:6]}"

            db = get_db()
            with db.cursor() as cur:
                cur.execute(
                    """
                    UPDATE products
                    SET category_id=%s, name=%s, slug=%s, description=%s,
                        benefits=%s, price=%s, unit_label=%s, package_type=%s,
                        package_quantity=%s, package_measure=%s,
                        stock_quantity=%s, image_url=%s, video_url=%s
                    WHERE id=%s
                    """,
                    (
                        data["category_id"], data["name"], slug,
                        data["description"], data["benefits"], data["price"],
                        data["unit_label"], data["package_type"],
                        data["package_quantity"], data["package_measure"],
                        data["stock"], image_url, video_url, product_id
                    )
                )
                replace_product_ingredients(product_id, data["ingredients"])
            db.commit()
            flash("Product updated successfully.", "success")
            return redirect(url_for("admin_products"))

        except (InvalidOperation, ValueError) as exc:
            get_db().rollback()
            flash(str(exc) or "Please check the product details.", "danger")
        except Exception:
            get_db().rollback()
            app.logger.exception("Admin product update failed")
            flash("Could not update product. Check the server log for details.", "danger")

    # Re-fetch after POST validation errors so the edit page has current DB data.
    product = query_one("SELECT * FROM products WHERE id=%s", (product_id,))
    ingredients = query_all(
        """
        SELECT ingredient_name, quantity, unit
        FROM product_ingredients
        WHERE product_id=%s
        ORDER BY display_order, id
        """,
        (product_id,)
    )
    return render_template(
        "admin/add_product.html",
        categories=categories,
        product=product,
        ingredients=ingredients,
        is_edit=True
    )


# ============================================================
# ADMIN PRODUCT VISIBILITY
# ============================================================

@app.post("/admin/products/<int:product_id>/toggle")
@admin_required
def toggle_product(product_id):

    execute(
        """
        UPDATE products
        SET is_active=IF(is_active=1, 0, 1)
        WHERE id=%s
        """,
        (product_id,)
    )

    flash(
        "Product visibility updated.",
        "success"
    )

    return redirect(
        url_for("admin_products")
    )


# ============================================================
# ERROR HANDLERS
# ============================================================

@app.errorhandler(403)
def forbidden(_error):

    return render_template(
        "error.html",
        code=403,
        message=(
            "You do not have permission "
            "to view this page."
        )
    ), 403


@app.errorhandler(404)
def not_found(_error):

    return render_template(
        "error.html",
        code=404,
        message=(
            "The page or product could not "
            "be found."
        )
    ), 404


# ============================================================
# CREATE ADMIN COMMAND
# ============================================================

@app.cli.command("create-admin")
def create_admin_command():
    """Create an administrator securely from terminal prompts."""

    import getpass

    name = input(
        "Admin full name: "
    ).strip()

    email = input(
        "Admin email: "
    ).strip().lower()

    password = getpass.getpass(
        "Admin password (minimum 12 characters): "
    )

    if (
        not name
        or not email
        or len(password) < 12
    ):
        print(
            "Name/email required; password must contain "
            "at least 12 characters."
        )

        return

    try:
        execute(
            """
            INSERT INTO users
                (
                    full_name,
                    email,
                    password_hash,
                    role
                )
            VALUES (%s, %s, %s, 'admin')
            """,
            (
                name,
                email,
                generate_password_hash(password)
            )
        )

        print(
            "Admin account created."
        )

    except pymysql.err.IntegrityError:
        print(
            "That email is already registered."
        )


# ============================================================
# HEALTH CHECK
# ============================================================

@app.get("/health")
def health():

    query_one(
        "SELECT 1 AS ok"
    )

    return {
        "status": "ok",
        "database": "connected"
    }

@app.route("/admin/products/<int:product_id>/delete", methods=["POST"])
@admin_required
def delete_product(product_id):
    product = query_one(
        "SELECT id, name FROM products WHERE id=%s",
        (product_id,)
    )

    if not product:
        flash("Product not found.", "danger")
        return redirect(url_for("admin_products"))

    try:
        execute(
            "DELETE FROM products WHERE id=%s",
            (product_id,)
        )

        flash(
            f"Product '{product['name']}' deleted successfully.",
            "success"
        )

    except Exception:
        get_db().rollback()
        app.logger.exception(
            "Product deletion failed for product ID %s",
            product_id
        )

        flash(
            "Product could not be deleted. It may be linked to existing orders or other records.",
            "danger"
        )

    return redirect(url_for("admin_products"))



# ============================================================
# BIRTHDAY GIFT ADMIN SETTINGS
# ============================================================



# ============================================================
# KIYARA DAIRY - PERSONALIZED BIRTHDAY GREETING AND PDF
# ============================================================

def _birthday_greeting_text(customer_name):
    """Create an automatic, personalized and heartfelt birthday message."""
    name = (customer_name or "Valued Customer").strip()
    name = name[:120] or "Valued Customer"

    return (
        "On this beautiful and special day, Team KIYARA Dairy wishes "
        f"you a very Happy Birthday, {name}! May your life always be "
        "filled with happiness, good health, endless love, and moments "
        "that make your heart smile. Every birthday is a beautiful new "
        "chapter, bringing fresh hopes, wonderful opportunities, and "
        "memories waiting to be created. May every dream you hold close "
        "to your heart find its way towards reality, and may you always "
        "have the courage to follow the path that makes you truly happy. "
        "We hope your days are surrounded by the warmth of family, the "
        "kindness of friends, and countless little surprises that make "
        "life meaningful. Your trust and support are precious to us. "
        "You are not just a customer; you are a valued member of our "
        "KIYARA family, and we feel grateful to be a small part of your "
        "everyday journey. As you celebrate another year of life, may "
        "the year ahead bring you peace, prosperity, good health, and "
        "beautiful reasons to smile every single day. Take time to "
        "celebrate yourself and all the wonderful things that make you "
        "unique. You deserve a day filled with love and a future filled "
        "with possibilities. With heartfelt wishes, affection, and "
        "warm birthday blessings, Team KIYARA Dairy celebrates you. "
        "Freshness you can trust, delivered with care."
    )



def _build_birthday_greeting_pdf(customer_name, greeting=None, gift_name=None, gift_quantity=1, gift_claim_url=None):
    """Return a branded KIYARA birthday greeting PDF as bytes."""
    greeting = greeting or _birthday_greeting_text(customer_name)

    logo_path = (
        BASE_DIR / "static" / "images"
        / "Kiyara Milk Products Logo.png"
    )

    if not logo_path.is_file():
        raise FileNotFoundError(
            f"KIYARA logo not found: {logo_path}"
        )

    pdf_buffer = BytesIO()

    document = SimpleDocTemplate(
        pdf_buffer,
        pagesize=A4,
        rightMargin=22 * mm,
        leftMargin=22 * mm,
        topMargin=48 * mm,
        bottomMargin=25 * mm,
        title=f"Birthday Wishes - {customer_name}",
        author="KIYARA Dairy",
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "KiyaraBirthdayTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=23,
        leading=30,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#8A5A16"),
        spaceAfter=12,
    )

    subtitle_style = ParagraphStyle(
        "KiyaraBirthdaySubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=16,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#777777"),
        spaceAfter=24,
    )

    greeting_style = ParagraphStyle(
        "KiyaraBirthdayGreeting",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=11,
        leading=20,
        alignment=4,
        textColor=colors.HexColor("#333333"),
        spaceAfter=18,
    )

    signature_style = ParagraphStyle(
        "KiyaraBirthdaySignature",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=19,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#8A5A16"),
    )

    # Add a clickable claim link only for a valid HTTP(S) claim URL.
    gift_claim_markup = ""
    claim_url = str(gift_claim_url or "").strip()

    if (
        claim_url.startswith(("https://", "http://"))
        and not any(character in claim_url for character in "\r\n")
    ):
        safe_claim_url = escape(claim_url).replace('"', "&quot;")
        gift_claim_markup = (
            '<br/><br/><link href="' + safe_claim_url
            + '" color="#8A5A16">'
            '<u><b>CLAIM YOUR BIRTHDAY GIFT</b></u></link>'
        )

    story = [
        Paragraph(
            "Happy Birthday!",
            title_style
        ),
        Paragraph(
            "A SPECIAL CELEBRATION FROM KIYARA DAIRY",
            subtitle_style
        ),
        Paragraph(
            f"<b>{escape(str(customer_name or 'Valued Customer'))}</b>",
            signature_style
        ),
        Spacer(1, 15),
        Paragraph(
            escape(greeting),
            greeting_style
        ),
        Spacer(1, 12),
        Paragraph(
            (
                "<b>Your KIYARA Birthday Gift</b><br/>"
                + escape(str(gift_name or "A special surprise"))
                + " &mdash; Quantity: " + escape(str(gift_quantity))
                + gift_claim_markup
            ),
            greeting_style
        ),
        Spacer(1, 22),
        Paragraph(
            "With warm wishes and lots of love,<br/>"
            "<b>Team KIYARA Dairy</b><br/>"
            "<font size='9'>Freshness you can trust, delivered with care.</font>",
            signature_style
        ),
    ]

    def draw_page_header(canvas, doc):
        canvas.saveState()

        canvas.drawImage(
            str(logo_path),
            22 * mm,
            A4[1] - 38 * mm,
            width=48 * mm,
            height=25 * mm,
            preserveAspectRatio=True,
            mask="auto",
        )

        canvas.setStrokeColor(
            colors.HexColor("#D6B36A")
        )
        canvas.setLineWidth(1)
        canvas.line(
            22 * mm,
            A4[1] - 42 * mm,
            A4[0] - 22 * mm,
            A4[1] - 42 * mm,
        )

        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(
            colors.HexColor("#888888")
        )
        canvas.drawCentredString(
            A4[0] / 2,
            14 * mm,
            "KIYARA DAIRY  |  MADE WITH CARE"
        )

        canvas.restoreState()

    document.build(
        story,
        onFirstPage=draw_page_header,
        onLaterPages=draw_page_header,
    )

    pdf_buffer.seek(0)
    return pdf_buffer.getvalue()


def _send_birthday_email(
    email,
    customer_name,
    subject,
    pdf_bytes,
    greeting=None,
    gift_claim_url=None,
):
    """Send a birthday email with its personalized PDF attachment."""
    host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    port = int(os.getenv("MAIL_PORT", "587"))
    username = os.getenv("MAIL_USERNAME", "")
    password = os.getenv("MAIL_PASSWORD", "")
    sender = os.getenv("MAIL_DEFAULT_SENDER", username)
    use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1"

    if not all([email, username, password, sender]):
        raise RuntimeError(
            "Email service is not configured. "
            "Check MAIL_USERNAME, MAIL_PASSWORD and "
            "MAIL_DEFAULT_SENDER in .env."
        )

    greeting = greeting or _birthday_greeting_text(customer_name)

    message = EmailMessage()
    message["Subject"] = subject or (
        f"Happy Birthday, {customer_name}! - KIYARA Dairy"
    )
    message["From"] = sender
    message["To"] = email

    body = (
        f"Dear {customer_name},\n\n"
        f"{greeting}\n\n"
    )

    if gift_claim_url:
        body += (
            "Your special birthday gift is waiting for you. "
            "Use the secure link below to view and claim your gift:\n"
            f"{gift_claim_url}\n\n"
        )

    body += (
        "Please find your personalized birthday greeting attached "
        "as a PDF.\n\n"
        "With warm wishes,\n"
        "Team KIYARA Dairy\n"
        "Freshness you can trust, delivered with care."
    )

    message.set_content(body)

    message.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename="KIYARA_Birthday_Greeting.pdf",
    )

    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(
            host, port, context=context, timeout=20
        ) as server:
            server.login(username, password)
            server.send_message(message)
    else:
        with smtplib.SMTP(
            host, port, timeout=20
        ) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(message)

    return True







def _send_birthday_greeting_once(user_id, source="login"):
    """Send one birthday greeting per customer/year, with duplicate protection."""
    if source == "login":
        enabled = os.getenv("BIRTHDAY_LOGIN_GREETING_ENABLED", "0").strip() == "1"
    elif source == "scheduler":
        enabled = os.getenv("BIRTHDAY_AUTOMATION_ENABLED", "0").strip() == "1"
    else:
        enabled = False

    if not enabled:
        return False

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    db = get_db()
    tracking = None
    email_sent = False

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, full_name, email, date_of_birth, is_active
                FROM users
                WHERE id=%s AND role='customer'
                FOR UPDATE
                """,
                (user_id,),
            )
            customer = cur.fetchone()

            if (
                not customer
                or not customer["is_active"]
                or not customer["email"]
                or not customer["date_of_birth"]
            ):
                db.rollback()
                return False

            dob = customer["date_of_birth"]
            if (dob.month, dob.day) != (today.month, today.day):
                db.rollback()
                return False

            cur.execute(
                """
                SELECT is_enabled, email_subject, greeting_message, gift_quantity
                FROM birthday_gift_settings
                WHERE id=1
                FOR UPDATE
                """
            )
            settings = cur.fetchone()

            if not settings or not settings["is_enabled"]:
                db.rollback()
                return False

            cur.execute(
                """
                SELECT id, status, offer_sent_at,
                       product_name_snapshot, gift_quantity
                FROM birthday_gift_claims
                WHERE user_id=%s AND birthday_year=%s
                FOR UPDATE
                """,
                (user_id, today.year),
            )
            claim = cur.fetchone()

            # Older offer workflow already recorded a successful greeting.
            if claim and claim.get("offer_sent_at"):
                cur.execute(
                    """
                    INSERT IGNORE INTO birthday_greeting_deliveries
                    (user_id, birthday_year, customer_name_snapshot,
                     email_snapshot, status, sent_at)
                    VALUES (%s,%s,%s,%s,'sent',%s)
                    """,
                    (
                        user_id,
                        today.year,
                        customer["full_name"][:120],
                        customer["email"][:255],
                        claim["offer_sent_at"],
                    ),
                )
                db.commit()
                return False

            cur.execute(
                """
                INSERT IGNORE INTO birthday_greeting_deliveries
                (user_id, birthday_year, customer_name_snapshot,
                 email_snapshot, status)
                VALUES (%s,%s,%s,%s,'pending')
                """,
                (
                    user_id,
                    today.year,
                    customer["full_name"][:120],
                    customer["email"][:255],
                ),
            )

            cur.execute(
                """
                SELECT id, status
                FROM birthday_greeting_deliveries
                WHERE user_id=%s AND birthday_year=%s
                FOR UPDATE
                """,
                (user_id, today.year),
            )
            tracking = cur.fetchone()

            if not tracking or tracking["status"] != "pending":
                db.rollback()
                return False

            cur.execute(
                """
                UPDATE birthday_greeting_deliveries
                SET status='sending',
                    attempt_count=attempt_count+1,
                    last_error=NULL
                WHERE id=%s AND status='pending'
                """,
                (tracking["id"],),
            )

            if cur.rowcount != 1:
                db.rollback()
                return False

        # Commit the reservation before contacting the email service.
        db.commit()

        customer_name = customer["full_name"]
        email = customer["email"]
        # Birthday wishes are generated automatically for every customer.
        # Admin-entered database text is not required for each birthday.
        greeting = _birthday_greeting_text(customer_name)

        gift_name = claim.get("product_name_snapshot") if claim else None
        gift_quantity = (
            claim.get("gift_quantity")
            if claim else settings.get("gift_quantity") or 1
        )

        claim_url = None
        if claim and claim["status"] == "offered":
            base_url = (
                os.getenv("BIRTHDAY_PUBLIC_BASE_URL")
                or os.getenv("PUBLIC_BASE_URL")
                or ""
            ).strip().rstrip("/")

            if base_url:
                claim_url = f"{base_url}/birthday-gift?claim_id={claim['id']}"
            else:
                claim_url = url_for(
                    "customer_birthday_gift",
                    claim_id=claim["id"],
                    _external=True,
                )

        pdf_bytes = _build_birthday_greeting_pdf(
            customer_name,
            greeting=greeting,
            gift_name=gift_name,
            gift_quantity=gift_quantity,
            gift_claim_url=claim_url,
        )

        _send_birthday_email(
            email,
            customer_name,
            settings.get("email_subject") or "Happy Birthday from KIYARA Dairy!",
            pdf_bytes,
            greeting=greeting,
            gift_claim_url=claim_url,
        )
        email_sent = True

        with db.cursor() as cur:
            cur.execute(
                """
                UPDATE birthday_greeting_deliveries
                SET status='sent', sent_at=%s, last_error=NULL
                WHERE id=%s AND status='sending'
                """,
                (
                    datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None),
                    tracking["id"],
                ),
            )
        db.commit()

        app.logger.info(
            "Birthday greeting sent for customer #%s via %s",
            user_id,
            source,
        )
        return True

    except Exception:
        db.rollback()

        if tracking and not email_sent:
            try:
                with db.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE birthday_greeting_deliveries
                        SET status='failed',
                            last_error='Email or PDF generation failed; manual review required.'
                        WHERE id=%s AND status='sending'
                        """,
                        (tracking["id"],),
                    )
                db.commit()
            except Exception:
                db.rollback()

        app.logger.exception(
            "Birthday greeting failed for customer #%s via %s",
            user_id,
            source,
        )
        return False


def _send_birthday_delivery_email(
    email,
    customer_name,
    claim_id,
    gift_name,
    delivery_reference,
    delivery_person_name,
    status,
):
    """Send a birthday gift dispatch/delivery update after DB commit."""

    host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    port = int(os.getenv("MAIL_PORT", "587"))
    username = os.getenv("MAIL_USERNAME", "")
    password = os.getenv("MAIL_PASSWORD", "")
    sender = os.getenv("MAIL_DEFAULT_SENDER", username)
    use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1"

    if not all([email, username, password, sender]):
        raise RuntimeError("Birthday delivery email configuration is missing.")

    if status == "dispatched":
        subject = "Your KIYARA birthday gift is on its way!"
        status_text = "Your birthday gift has been dispatched."
    elif status == "delivered":
        subject = "Your KIYARA birthday gift has been delivered!"
        status_text = "Your birthday gift has been marked as delivered."
    else:
        raise ValueError("Unsupported birthday delivery email status.")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = email

    message.set_content(
        f"Dear {customer_name or 'Customer'},\n\n"
        f"{status_text}\n\n"
        f"Gift: {gift_name or 'KIYARA Birthday Gift'}\n"
        f"Claim ID: {claim_id}\n"
        f"KIYARA Delivery Reference: {delivery_reference}\n"
        f"Delivery Person: {delivery_person_name or 'KIYARA Delivery Team'}\n\n"
        "Thank you for celebrating with KIYARA Dairy.\n\n"
        "With warm wishes,\n"
        "Team KIYARA Dairy\n"
        "Freshness you can trust, delivered with care."
    )

    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as server:
            server.login(username, password)
            server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(message)

    return True


def _birthday_otp_digest(claim_id, user_id, email, otp):
    """Create a claim-specific OTP HMAC digest."""

    payload = (
        f"birthday:{claim_id}:{user_id}:"
        f"{email.strip().lower()}:{otp}"
    ).encode("utf-8")

    secret = app.config["SECRET_KEY"].encode("utf-8")

    return hmac.new(
        secret,
        payload,
        hashlib.sha256
    ).hexdigest()


def _send_birthday_otp_email(email, name, otp, verification_url=None):
    """Send birthday gift verification OTP by email."""

    host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    port = int(os.getenv("MAIL_PORT", "587"))
    username = os.getenv("MAIL_USERNAME", "")
    password = os.getenv("MAIL_PASSWORD", "")
    sender = os.getenv("MAIL_DEFAULT_SENDER", username)

    use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1"

    if not all([username, password, sender]):
        raise RuntimeError("Birthday OTP email configuration is missing.")

    message = EmailMessage()
    message["Subject"] = "KIYARA Dairy Birthday Gift Verification"
    message["From"] = sender
    message["To"] = email

    message.set_content(
        f"Hello {name},\n\n"
        "Thank you for choosing KIYARA Dairy!\n\n"
        f"Your birthday gift verification code is {otp}.\n"
        "This code expires in 10 minutes.\n"
        "Do not share this code with anyone.\n\n"
        + (
            "Click this secure link to open your verification page:\n"
            + verification_url + "\n\n"
            if verification_url else ""
        )
        + "Warm wishes,\n"
        + "Team KIYARA Dairy"
    )

    context = ssl.create_default_context()

    if use_ssl:
        with smtplib.SMTP_SSL(
            host, port, context=context, timeout=20
        ) as server:
            server.login(username, password)
            server.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(username, password)
            server.send_message(message)


def _send_birthday_admin_email(subject, body):
    """Email every active admin individually about a verified birthday gift."""
    admins = query_all(
        """SELECT full_name, email FROM users
           WHERE role='admin' AND is_active=1
             AND email IS NOT NULL AND TRIM(email) <> ''
           ORDER BY id"""
    )
    if not admins:
        current_app.logger.warning("No active admin email addresses found for birthday notification.")
        return 0

    host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    port = int(os.getenv("MAIL_PORT", "587"))
    username = os.getenv("MAIL_USERNAME", "")
    password = os.getenv("MAIL_PASSWORD", "")
    sender = os.getenv("MAIL_DEFAULT_SENDER", username)
    use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1"
    if not all([username, password, sender]):
        raise RuntimeError("Birthday admin email configuration is missing.")

    sent = 0
    context = ssl.create_default_context()
    for admin in admins:
        message = EmailMessage()
        message["Subject"] = subject[:200]
        message["From"] = sender
        message["To"] = admin["email"]
        message.set_content(
            f"Hello {admin.get('full_name') or 'KIYARA Admin'},\n\n"
            f"{body}\n\n"
            "Please sign in to the KIYARA Dairy admin dashboard to manage this claim.\n"
        )
        if use_ssl:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=20) as server:
                server.login(username, password)
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=20) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(username, password)
                server.send_message(message)
        sent += 1
    return sent


@app.get("/birthday-gift")
@login_required
def customer_birthday_gift():
    """Display the logged-in customer's birthday gift page."""

    # Only customers can access the birthday gift page.
    if g.user.get("role") != "customer":
        return redirect(url_for("admin_dashboard"))

    user_id = g.user["id"]

    # Fetch the customer's basic profile.
    customer = query_one(
        """
        SELECT
            id,
            full_name,
            date_of_birth,
            email,
            is_active
        FROM users
        WHERE id=%s
        """,
        (user_id,)
    )

    if not customer:
        abort(404)

    if not customer.get("is_active"):
        abort(403)

    # All birthday eligibility checks use Indian Standard Time.
    today = datetime.now(
        ZoneInfo("Asia/Kolkata")
    ).date()

    # Read birthday programme settings.
    settings = query_one(
        """
        SELECT
            is_enabled,
            gift_product_id,
            gift_quantity,
            email_subject,
            greeting_message
        FROM birthday_gift_settings
        WHERE id=1
        """
    )

    # Fetch this customer's claim for the current calendar year.
    # Tracking and delivery fields are included for customer visibility.
    claim = query_one(
        """
        SELECT
            id,
            user_id,
            birthday_year,
            gift_product_id,
            product_name_snapshot,
            gift_quantity,
            status,
            recipient_name,
            recipient_phone,
            delivery_address,
            tracking_reference,
            created_at,
            otp_verified_at,
            stock_deducted_at,
            ready_at,
            dispatched_at,
            delivered_at,
            delivery_person_name,
            assigned_at,
            picked_up_at,
            out_for_delivery_at,
            arrived_at,
            delivery_handover_verified_at
        FROM birthday_gift_claims
        WHERE user_id=%s
          AND birthday_year=%s
        LIMIT 1
        """,
        (user_id, today.year)
    )

    # Load chronological events for this customer's own claim.
    claim_events = []
    if claim:
        claim_events = query_all(
            """
            SELECT
                id,
                event_type,
                description,
                created_at
            FROM birthday_gift_events
            WHERE claim_id=%s
            ORDER BY created_at ASC, id ASC
            """,
            (claim["id"],)
        )

    # Validate a claim-specific link without allowing access to
    # another customer's claim.
    requested_claim_id = (request.args.get("claim_id") or "").strip()
    if requested_claim_id:
        try:
            requested_claim_id = int(requested_claim_id)
        except (TypeError, ValueError):
            abort(404)

        if not claim or int(claim["id"]) != requested_claim_id:
            abort(404)

    # Load only addresses belonging to this customer.
    addresses = query_all(
        """
        SELECT
            id,
            recipient_name,
            phone,
            address_line1,
            address_line2,
            landmark,
            city,
            district,
            state,
            postal_code,
            country,
            address_type,
            is_default
        FROM addresses
        WHERE user_id=%s
        ORDER BY is_default DESC, id DESC
        """,
        (user_id,)
    )

    # Determine whether today is the customer's birthday.
    birthday_today = False

    dob = customer.get("date_of_birth")

    if dob:
        birthday_today = (
            dob.month == today.month
            and dob.day == today.day
        )

    # Never activate the programme from this customer page.
    programme_enabled = bool(
        settings
        and settings.get("is_enabled")
    )

    # A gift can only be requested on the registered birthday.
    birthday_eligible = bool(
        birthday_today
        and programme_enabled
        and dob
        and customer.get("email")
    )

    return render_template(
        "user/birthday_gift.html",
        customer=customer,
        settings=settings,
        claim=claim,
        claim_events=claim_events,
        addresses=addresses,
        today=today,
        birthday_today=birthday_today,
        birthday_eligible=birthday_eligible,
        programme_enabled=programme_enabled
    )

@app.post("/birthday-gift/accept")
@login_required
def accept_birthday_gift():
    """Create a birthday gift claim and request email OTP."""

    if g.user.get("role") != "customer":
        abort(403)

    db = get_db()
    claim_id = None

    address_raw = (request.form.get("address_id") or "").strip()

    try:
        address_id = int(address_raw)
        if address_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        flash("Please select a valid saved delivery address.", "danger")
        return redirect(url_for("customer_birthday_gift"))

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    now_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)

    otp = f"{secrets.randbelow(1000000):06d}"

    try:
        with db.cursor() as cur:
            # Lock customer record and verify birthday eligibility.
            cur.execute(
                """
                SELECT id, full_name, email, date_of_birth, is_active
                FROM users
                WHERE id=%s
                FOR UPDATE
                """,
                (g.user["id"],)
            )
            customer = cur.fetchone()

            if not customer or not customer["is_active"]:
                raise ValueError("Your customer account is unavailable.")

            dob = customer.get("date_of_birth")

            if not dob or (dob.month, dob.day) != (today.month, today.day):
                raise ValueError("Birthday gift acceptance is available only on your registered birthday.")

            if not customer.get("email"):
                raise ValueError("Your account does not have an email address.")

            # Lock programme settings.
            cur.execute(
                """
                SELECT is_enabled, gift_product_id, gift_quantity
                FROM birthday_gift_settings
                WHERE id=1
                FOR UPDATE
                """
            )
            settings = cur.fetchone()

            if not settings or not settings["is_enabled"]:
                raise ValueError("The birthday gift programme is currently closed.")

            configured_product_id = settings.get("gift_product_id")
            configured_quantity = int(settings.get("gift_quantity") or 0)

            # Verify that this address belongs to this customer.
            cur.execute(
                """
                SELECT *
                FROM addresses
                WHERE id=%s AND user_id=%s
                FOR UPDATE
                """,
                (address_id, customer["id"])
            )
            address = cur.fetchone()

            if not address:
                raise ValueError("The selected delivery address is invalid.")

            address_parts = [
                address.get("address_line1"),
                address.get("address_line2"),
                address.get("landmark"),
                address.get("city"),
                address.get("district"),
                address.get("state"),
                address.get("postal_code"),
                address.get("country"),
            ]

            delivery_address = ", ".join(
                str(part).strip()
                for part in address_parts
                if part and str(part).strip()
            )

            if not delivery_address:
                raise ValueError("The selected delivery address is incomplete.")

            # Check the one-claim-per-customer-per-year restriction.
            cur.execute(
                """
                SELECT id, status
                FROM birthday_gift_claims
                WHERE user_id=%s AND birthday_year=%s
                FOR UPDATE
                """,
                (customer["id"], today.year)
            )
            existing_claim = cur.fetchone()

            # An emailed offer keeps its original gift product and quantity snapshot,
            # even if an administrator changes programme settings later.
            if existing_claim:
                if existing_claim["status"] != "offered":
                    raise ValueError(
                        "A birthday gift claim already exists for this year."
                    )
                product_id = existing_claim["gift_product_id"]
                gift_quantity = int(existing_claim["gift_quantity"])
            else:
                product_id = configured_product_id
                gift_quantity = configured_quantity
                if not product_id or gift_quantity < 1:
                    raise ValueError("Birthday gift settings are incomplete.")

            # Lock the exact product attached to this offer and confirm live stock.
            cur.execute(
                """SELECT id,name,stock_quantity FROM products
                   WHERE id=%s AND is_active=1 FOR UPDATE""",
                (product_id,)
            )
            product = cur.fetchone()
            if not product or int(product["stock_quantity"]) < gift_quantity:
                raise ValueError("The birthday gift is currently out of stock.")

            if existing_claim:
                claim_id = existing_claim["id"]

                # Retry OTP only for an existing, unverified offer.
                cur.execute(
                    """
                    UPDATE birthday_gift_claims
                    SET gift_product_id=%s,
                        product_name_snapshot=%s,
                        gift_quantity=%s,
                        address_id=%s,
                        recipient_name=%s,
                        recipient_phone=%s,
                        delivery_address=%s,
                        status='otp_pending',
                        otp_hash=%s,
                        otp_expires_at=%s,
                        otp_attempts=0
                    WHERE id=%s AND user_id=%s AND status='offered'
                    """,
                    (
                        product["id"],
                        product["name"],
                        gift_quantity,
                        address_id,
                        address.get("recipient_name"),
                        address.get("phone"),
                        delivery_address,
                        _birthday_otp_digest(
                            claim_id, customer["id"], customer["email"], otp
                        ),
                        now_ist + timedelta(minutes=10),
                        claim_id,
                        customer["id"],
                    )
                )

                if cur.rowcount != 1:
                    raise ValueError("The birthday claim changed. Please try again.")

            else:
                cur.execute(
                    """SELECT COALESCE(SUM(gift_quantity),0) AS reserved
                       FROM birthday_gift_claims
                       WHERE birthday_year=%s AND gift_product_id=%s
                         AND status IN ('offered','otp_pending')""",
                    (today.year, product_id)
                )
                reserved_quantity = int(cur.fetchone()["reserved"] or 0)
                if int(product["stock_quantity"]) - reserved_quantity < gift_quantity:
                    raise ValueError("The birthday gift is currently reserved for other customers or out of stock.")

                cur.execute(
                    """
                    INSERT INTO birthday_gift_claims
                        (
                            user_id, birthday_year, gift_product_id,
                            product_name_snapshot, gift_quantity,
                            status, otp_hash, otp_expires_at,
                            otp_attempts, address_id,
                            recipient_name, recipient_phone,
                            delivery_address
                        )
                    VALUES (%s,%s,%s,%s,%s,'otp_pending',%s,%s,0,%s,%s,%s,%s)
                    """,
                    (
                        customer["id"],
                        today.year,
                        product["id"],
                        product["name"],
                        gift_quantity,
                        "PENDING_HASH_PLACEHOLDER",
                        now_ist + timedelta(minutes=10),
                        address_id,
                        address.get("recipient_name"),
                        address.get("phone"),
                        delivery_address,
                    )
                )
                claim_id = cur.lastrowid

                # Replace the temporary value with a claim-specific digest.
                cur.execute(
                    """
                    UPDATE birthday_gift_claims
                    SET otp_hash=%s
                    WHERE id=%s AND user_id=%s
                    """,
                    (
                        _birthday_otp_digest(
                            claim_id, customer["id"], customer["email"], otp
                        ),
                        claim_id,
                        customer["id"],
                    )
                )

            cur.execute(
                """
                INSERT INTO birthday_gift_events
                    (claim_id, actor_user_id, event_type, description)
                VALUES (%s,%s,'otp_requested','Customer requested birthday gift verification.')
                """,
                (claim_id, customer["id"])
            )

        # Commit the claim before attempting external email delivery.
        db.commit()

    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("customer_birthday_gift"))

    except Exception:
        db.rollback()
        current_app.logger.exception("Birthday gift acceptance failed")
        flash("We could not process your birthday gift request. Please try again.", "danger")
        return redirect(url_for("customer_birthday_gift"))

    # Send OTP only after the database claim is safely committed.
    try:
        verification_url = url_for(
            "customer_birthday_gift",
            claim_id=claim_id,
            _external=True
        )

        _send_birthday_otp_email(
            customer["email"],
            customer["full_name"],
            otp,
            verification_url=verification_url
        )

    except Exception:
        current_app.logger.exception(
            "Birthday OTP email delivery failed for claim %s", claim_id
        )

        # Restore the claim to a retryable state.
        try:
            with db.cursor() as cur:
                cur.execute(
                    """
                    UPDATE birthday_gift_claims
                    SET status='offered',
                        otp_hash=NULL,
                        otp_expires_at=NULL,
                        otp_attempts=0
                    WHERE id=%s
                      AND user_id=%s
                      AND status='otp_pending'
                    """,
                    (claim_id, g.user["id"])
                )

                cur.execute(
                    """
                    INSERT INTO birthday_gift_events
                        (claim_id, actor_user_id, event_type, description)
                    VALUES (%s,%s,'otp_delivery_failed','Birthday OTP email delivery failed.')
                    """,
                    (claim_id, g.user["id"])
                )

            db.commit()

        except Exception:
            db.rollback()
            current_app.logger.exception(
                "Could not restore birthday claim after email failure"
            )

        flash(
            "Your gift request was saved, but the verification email could not be sent. Please retry.",
            "danger"
        )
        return redirect(url_for("customer_birthday_gift"))

    flash("Verification code sent to your registered email address.", "success")
    return redirect(url_for("customer_birthday_gift"))


@app.post("/birthday-gift/verify")
@login_required
def verify_birthday_gift_otp():
    """Verify birthday OTP and deduct gift stock exactly once."""

    if g.user.get("role") != "customer":
        abort(403)

    db = get_db()

    # Validate claim ID.
    try:
        claim_id = int(request.form.get("claim_id", ""))
        if claim_id <= 0:
            raise ValueError
    except (TypeError, ValueError):
        flash("Invalid birthday gift request.", "danger")
        return redirect(url_for("customer_birthday_gift"))

    otp = (request.form.get("otp") or "").strip()
    otp_format_valid = bool(re.fullmatch(r"\d{6}", otp))

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    now_ist = datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)

    outcome = None
    customer_id = g.user["id"]
    gift_name = None
    gift_quantity = 0

    try:
        with db.cursor() as cur:

            # Lock order: customer -> settings -> product -> claim.
            cur.execute(
                """
                SELECT id, full_name, email, date_of_birth, is_active
                FROM users
                WHERE id=%s
                FOR UPDATE
                """,
                (customer_id,)
            )
            customer = cur.fetchone()

            if not customer or not customer["is_active"]:
                raise ValueError("Your customer account is unavailable.")

            dob = customer.get("date_of_birth")

            if not dob or (dob.month, dob.day) != (today.month, today.day):
                raise ValueError("Birthday verification is available only on your registered birthday.")

            cur.execute(
                """
                SELECT is_enabled, gift_product_id, gift_quantity
                FROM birthday_gift_settings
                WHERE id=1
                FOR UPDATE
                """
            )
            settings = cur.fetchone()

            if not settings or not settings["is_enabled"]:
                raise ValueError("The birthday gift programme is currently closed.")

            # Read the claim's product ID first, then lock that exact product.
            # This preserves the product/quantity snapshot if an admin changes settings
            # after the offer was issued.
            cur.execute(
                """SELECT gift_product_id FROM birthday_gift_claims
                   WHERE id=%s AND user_id=%s""",
                (claim_id, customer_id)
            )
            claim_reference = cur.fetchone()
            if not claim_reference:
                raise ValueError("Birthday gift claim not found.")
            product_id = claim_reference["gift_product_id"]

            cur.execute(
                """
                SELECT id, name, stock_quantity
                FROM products
                WHERE id=%s AND is_active=1
                FOR UPDATE
                """,
                (product_id,)
            )
            product = cur.fetchone()
            if not product:
                raise ValueError("The birthday gift product is unavailable.")

            # Lock and re-read the claim after locking its product.
            cur.execute(
                """
                SELECT *
                FROM birthday_gift_claims
                WHERE id=%s AND user_id=%s
                FOR UPDATE
                """,
                (claim_id, customer_id)
            )
            claim = cur.fetchone()

            if not claim:
                raise ValueError("Birthday gift claim not found.")

            if claim["status"] != "otp_pending":
                raise ValueError("This birthday gift verification is no longer active.")

            if claim["birthday_year"] != today.year:
                raise ValueError("This birthday gift claim has expired.")

            if not customer.get("email"):
                raise ValueError("Your registered email address is unavailable.")

            # Expired OTP: restore the offer so the customer can retry.
            expiry = claim.get("otp_expires_at")

            if not expiry or expiry <= now_ist:
                cur.execute(
                    """
                    UPDATE birthday_gift_claims
                    SET status='offered',
                        otp_hash=NULL,
                        otp_expires_at=NULL,
                        otp_attempts=0
                    WHERE id=%s
                      AND user_id=%s
                      AND status='otp_pending'
                    """,
                    (claim_id, customer_id)
                )

                cur.execute(
                    """
                    INSERT INTO birthday_gift_events
                        (claim_id, actor_user_id, event_type, description)
                    VALUES (%s,%s,'otp_expired','Birthday OTP expired.')
                    """,
                    (claim_id, customer_id)
                )

                outcome = "expired"

            else:
                expected_hash = _birthday_otp_digest(
                    claim_id,
                    customer_id,
                    customer["email"],
                    otp
                ) if otp_format_valid else ""

                stored_hash = claim.get("otp_hash") or ""

                otp_valid = (
                    otp_format_valid
                    and bool(stored_hash)
                    and hmac.compare_digest(expected_hash, stored_hash)
                )

                if not otp_valid:
                    attempts = int(claim.get("otp_attempts") or 0) + 1

                    if attempts >= 5:
                        cur.execute(
                            """
                            UPDATE birthday_gift_claims
                            SET status='offered',
                                otp_hash=NULL,
                                otp_expires_at=NULL,
                                otp_attempts=5
                            WHERE id=%s
                              AND user_id=%s
                              AND status='otp_pending'
                            """,
                            (claim_id, customer_id)
                        )
                        outcome = "locked"
                    else:
                        cur.execute(
                            """
                            UPDATE birthday_gift_claims
                            SET otp_attempts=%s
                            WHERE id=%s
                              AND user_id=%s
                              AND status='otp_pending'
                            """,
                            (attempts, claim_id, customer_id)
                        )
                        outcome = "wrong"

                    cur.execute(
                        """
                        INSERT INTO birthday_gift_events
                            (claim_id, actor_user_id, event_type, description)
                        VALUES (%s,%s,'otp_failed',%s)
                        """,
                        (
                            claim_id,
                            customer_id,
                            f"Incorrect birthday OTP attempt {attempts}.",
                        )
                    )

                else:
                    # Final stock check and deduction under product lock.
                    gift_quantity = int(claim["gift_quantity"])

                    if gift_quantity < 1:
                        raise ValueError("Invalid birthday gift quantity.")

                    cur.execute(
                        """
                        UPDATE products
                        SET stock_quantity = stock_quantity - %s
                        WHERE id=%s
                          AND is_active=1
                          AND stock_quantity >= %s
                        """,
                        (gift_quantity, product_id, gift_quantity)
                    )

                    if cur.rowcount != 1:
                        raise ValueError(
                            "Sorry, the birthday gift is now out of stock."
                        )

                    cur.execute(
                        "SELECT stock_quantity FROM products WHERE id=%s",
                        (product_id,)
                    )
                    stock_row = cur.fetchone()

                    if not stock_row:
                        raise ValueError("Could not confirm updated gift stock.")

                    stock_after = int(stock_row["stock_quantity"])

                    # Record the stock movement in the same transaction.
                    cur.execute(
                        """
                        INSERT INTO inventory_movements
                            (
                                product_id, user_id, movement_type,
                                quantity_change, stock_after,
                                reference_type, reference_id, note
                            )
                        VALUES (%s,%s,'adjustment',%s,%s,
                                'birthday_gift',%s,%s)
                        """,
                        (
                            product_id,
                            customer_id,
                            -gift_quantity,
                            stock_after,
                            claim_id,
                            "Birthday gift verified and issued.",
                        )
                    )

                    # Mark the claim verified exactly once.
                    cur.execute(
                        """
                        UPDATE birthday_gift_claims
                        SET status='verified',
                            otp_verified_at=%s,
                            stock_deducted_at=%s,
                            otp_hash=NULL,
                            otp_expires_at=NULL
                        WHERE id=%s
                          AND user_id=%s
                          AND status='otp_pending'
                          AND stock_deducted_at IS NULL
                        """,
                        (now_ist, now_ist, claim_id, customer_id)
                    )

                    if cur.rowcount != 1:
                        raise ValueError(
                            "The birthday gift claim changed. Please contact support."
                        )

                    cur.execute(
                        """
                        INSERT INTO birthday_gift_events
                            (claim_id, actor_user_id, event_type, description)
                        VALUES (%s,%s,'verified',
                                'OTP verified and gift stock deducted.')
                        """,
                        (claim_id, customer_id)
                    )

                    gift_name = product["name"]
                    outcome = "success"

        # Claim, stock and inventory movement commit together.
        db.commit()

    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("customer_birthday_gift"))

    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Birthday OTP verification failed for claim %s", claim_id
        )
        flash(
            "We could not verify your birthday gift. Please try again.",
            "danger"
        )
        return redirect(url_for("customer_birthday_gift"))

    # Handle OTP outcomes after saving attempt/expiry information.
    if outcome == "expired":
        flash("Your OTP has expired. Please request a new verification code.", "warning")
        return redirect(url_for("customer_birthday_gift"))

    if outcome == "wrong":
        flash("Incorrect OTP. Please check your email and try again.", "danger")
        return redirect(url_for("customer_birthday_gift"))

    if outcome == "locked":
        flash("You have reached the 5-attempt limit. Please request a new OTP.", "warning")
        return redirect(url_for("customer_birthday_gift"))

    if outcome == "success":
        # Notifications happen only after the stock transaction commits.
        try:
            _subscription_notify(
                customer_id,
                "Birthday gift verified!",
                f"Your birthday gift ({gift_name}) has been verified. Our team will prepare it for delivery.",
                url_for("customer_birthday_gift")
            )
        except Exception:
            current_app.logger.exception(
                "Could not create customer birthday notification for claim %s",
                claim_id
            )

        try:
            _subscription_notify_admins(
                "Birthday gift verified",
                f"Customer {customer['full_name']} verified birthday gift claim #{claim_id}. Gift: {gift_name}.",
                url_for("admin_birthday_gifts")
            )
        except Exception:
            current_app.logger.exception(
                "Could not create admin birthday notification for claim %s",
                claim_id
            )

        try:
            _send_birthday_admin_email(
                f"KIYARA Birthday Gift Verified - Claim #{claim_id}",
                (
                    f"Customer: {customer['full_name']}\n"
                    f"Customer email: {customer['email']}\n"
                    f"Claim ID: {claim_id}\n"
                    f"Gift: {gift_name}\n"
                    f"Quantity: {gift_quantity}\n"
                    "The customer has successfully verified the email OTP. "
                    "Gift stock was deducted in the same database transaction."
                )
            )
        except Exception:
            current_app.logger.exception(
                "Admin birthday verification email failed for claim %s",
                claim_id
            )

        flash(
            "Your birthday gift has been verified successfully! Our team will prepare it for you.",
            "success"
        )
        return redirect(url_for("customer_birthday_gift"))

    flash("Unable to verify your birthday gift. Please try again.", "danger")
    return redirect(url_for("customer_birthday_gift"))

@app.post("/admin/birthday-gifts/claim/update")
@admin_required
def admin_update_birthday_claim():
    """Admin may mark a verified birthday gift as ready only."""
    claim_id_raw = (request.form.get("claim_id") or "").strip()
    new_status = (request.form.get("status") or "").strip().lower()

    try:
        claim_id = int(claim_id_raw)
        if claim_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        flash("Invalid birthday claim ID.", "danger")
        return redirect(url_for("admin_birthday_gifts"))

    if new_status != "ready":
        flash(
            "Admin can only mark a verified gift as ready. "
            "Delivery progress is controlled by the assigned partner.",
            "warning"
        )
        return redirect(url_for("admin_birthday_gifts"))

    db = get_db()

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT id, user_id, status
                FROM birthday_gift_claims
                WHERE id=%s
                FOR UPDATE
                """,
                (claim_id,)
            )
            claim = cur.fetchone()

            if not claim:
                raise ValueError("Birthday claim not found.")

            if claim["status"] != "verified":
                raise ValueError(
                    "Only verified birthday claims can be marked ready."
                )

            cur.execute(
                """
                UPDATE birthday_gift_claims
                SET status='ready', ready_at=NOW()
                WHERE id=%s AND status='verified'
                """,
                (claim_id,)
            )
            if cur.rowcount != 1:
                raise RuntimeError("Birthday claim status update failed.")

            cur.execute(
                """
                INSERT INTO birthday_gift_events
                    (claim_id, actor_user_id, event_type, description)
                VALUES (%s, %s, 'admin_ready', %s)
                """,
                (
                    claim_id,
                    g.user["id"],
                    "Birthday gift marked as ready by admin."
                )
            )

        db.commit()

    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("admin_birthday_gifts"))
    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Admin birthday ready update failed for claim %s",
            claim_id
        )
        flash("Could not update the birthday claim.", "danger")
        return redirect(url_for("admin_birthday_gifts"))

    try:
        _subscription_notify(
            claim["user_id"],
            "Birthday gift update",
            "Your birthday gift is ready for delivery partner assignment.",
            url_for("customer_birthday_gift")
        )
    except Exception:
        current_app.logger.exception(
            "Birthday ready notification failed for claim %s",
            claim_id
        )

    flash(
        "Birthday claim #" + str(claim_id) + " marked ready.",
        "success"
    )
    return redirect(url_for("admin_birthday_gifts"))


@app.post("/admin/birthday-gifts/claim/assign")
@admin_required
def admin_assign_birthday_claim():
    """Assign a ready birthday claim to one active delivery partner."""
    claim_raw = (request.form.get("claim_id") or "").strip()
    partner_raw = (request.form.get("partner_id") or "").strip()

    try:
        claim_id = int(claim_raw)
        partner_id = int(partner_raw)
        if claim_id < 1 or partner_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        flash("Invalid claim or delivery partner.", "danger")
        return redirect(url_for("admin_birthday_gifts"))

    db = get_db()
    customer_id = None
    partner_name = None
    tracking_reference = None

    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT
                    id, user_id, birthday_year, status,
                    recipient_name, recipient_phone, delivery_address,
                    tracking_reference
                FROM birthday_gift_claims
                WHERE id=%s
                FOR UPDATE
                """,
                (claim_id,)
            )
            claim = cur.fetchone()

            if not claim:
                raise ValueError("Birthday claim not found.")

            if claim["status"] != "ready":
                raise ValueError(
                    "Only ready birthday claims can be assigned."
                )

            if (
                not claim.get("recipient_name")
                or not claim.get("recipient_phone")
                or not claim.get("delivery_address")
            ):
                raise ValueError(
                    "Customer delivery details are incomplete."
                )

            cur.execute(
                """
                SELECT id, full_name
                FROM users
                WHERE id=%s
                  AND role='delivery_partner'
                  AND is_active=1
                FOR UPDATE
                """,
                (partner_id,)
            )
            partner = cur.fetchone()

            if not partner:
                raise ValueError(
                    "Selected delivery partner is unavailable or inactive."
                )

            tracking_reference = (
                claim.get("tracking_reference")
                or (
                    f"KIYARA-BDAY-{int(claim['birthday_year'])}-"
                    f"{int(claim_id):06d}"
                )
            )
            partner_name = partner["full_name"]
            customer_id = claim["user_id"]

            cur.execute(
                """
                UPDATE birthday_gift_claims
                SET status='assigned',
                    delivery_partner_user_id=%s,
                    delivery_person_name=%s,
                    assigned_at=NOW(),
                    tracking_reference=%s
                WHERE id=%s AND status='ready'
                """,
                (
                    partner_id,
                    partner_name,
                    tracking_reference,
                    claim_id
                )
            )

            if cur.rowcount != 1:
                raise RuntimeError("Birthday partner assignment failed.")

            cur.execute(
                """
                INSERT INTO birthday_gift_events
                    (claim_id, actor_user_id, event_type, description)
                VALUES (%s, %s, 'admin_assigned', %s)
                """,
                (
                    claim_id,
                    g.user["id"],
                    (
                        "Birthday gift assigned to delivery partner "
                        + partner_name
                        + ". Tracking reference: "
                        + tracking_reference
                    )[:500]
                )
            )

        db.commit()

    except ValueError as exc:
        db.rollback()
        flash(str(exc), "warning")
        return redirect(url_for("admin_birthday_gifts"))
    except Exception:
        db.rollback()
        current_app.logger.exception(
            "Birthday partner assignment failed for claim %s",
            claim_id
        )
        flash("Could not assign the delivery partner.", "danger")
        return redirect(url_for("admin_birthday_gifts"))

    # Notifications are written only after the assignment commits.
    try:
        _subscription_notify(
            customer_id,
            "Birthday gift partner assigned",
            (
                "A delivery partner has been assigned to your birthday gift. "
                "Tracking reference: " + tracking_reference
            ),
            url_for("customer_birthday_gift")
        )
    except Exception:
        current_app.logger.exception(
            "Customer assignment notification failed for claim %s",
            claim_id
        )

    try:
        _subscription_notify(
            partner_id,
            "New birthday gift delivery assigned",
            (
                "A birthday gift delivery has been assigned to you. "
                "Reference: " + tracking_reference
            ),
            url_for("delivery_partner_dashboard")
        )
    except Exception:
        current_app.logger.exception(
            "Partner assignment notification failed for claim %s",
            claim_id
        )

    flash(
        "Birthday claim #" + str(claim_id)
        + " assigned to " + partner_name + ".",
        "success"
    )
    return redirect(url_for("admin_birthday_gifts"))


@app.route("/admin/birthday-gifts", methods=["GET", "POST"])
@admin_required
def admin_birthday_gifts():
    """
    Admin birthday gift settings and claim management page.

    Saving settings does not create claims, send emails,
    generate OTPs, or deduct product stock.
    """

    if request.method == "POST":
        db = get_db()

        try:
            enabled = (
                1 if request.form.get("is_enabled") == "1" else 0
            )

            product_raw = (
                request.form.get("gift_product_id") or ""
            ).strip()

            product_id = int(product_raw) if product_raw else None

            quantity = int(
                request.form.get("gift_quantity", "1")
            )

            email_subject = (
                request.form.get("email_subject") or ""
            ).strip()

            greeting = (
                request.form.get("greeting_message") or ""
            ).strip()

            # Validate quantity.
            if quantity < 1 or quantity > 20:
                raise ValueError(
                    "Gift quantity must be between 1 and 20."
                )

            # Validate email subject.
            if len(email_subject) > 200:
                raise ValueError(
                    "Email subject cannot exceed 200 characters."
                )

            # Validate greeting.
            if len(greeting) > 5000:
                raise ValueError(
                    "Greeting message cannot exceed 5000 characters."
                )

            # Validate selected product.
            if enabled and not product_id:
                raise ValueError(
                    "Select a gift product before enabling birthday gifts."
                )

            if product_id:
                product = query_one(
                    """
                    SELECT id, name, stock_quantity
                    FROM products
                    WHERE id = %s
                      AND is_active = 1
                    """,
                    (product_id,)
                )

                if not product:
                    raise ValueError(
                        "Selected product is unavailable or inactive."
                    )

                if enabled and product["stock_quantity"] < quantity:
                    raise ValueError(
                        "Selected gift product does not have enough stock."
                    )

            # Save settings.
            with db.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO birthday_gift_settings
                    (
                        id,
                        is_enabled,
                        gift_product_id,
                        gift_quantity,
                        email_subject,
                        greeting_message,
                        updated_by
                    )
                    VALUES (1, %s, %s, %s, %s, %s, %s)

                    ON DUPLICATE KEY UPDATE
                        is_enabled = VALUES(is_enabled),
                        gift_product_id = VALUES(gift_product_id),
                        gift_quantity = VALUES(gift_quantity),
                        email_subject = VALUES(email_subject),
                        greeting_message = VALUES(greeting_message),
                        updated_by = VALUES(updated_by)
                    """,
                    (
                        enabled,
                        product_id,
                        quantity,
                        email_subject or None,
                        greeting or None,
                        g.user["id"]
                    )
                )

            db.commit()

            flash(
                "Birthday gift settings saved successfully.",
                "success"
            )

            return redirect(
                url_for("admin_birthday_gifts")
            )

        except ValueError as exc:
            db.rollback()

            flash(
                str(exc),
                "danger"
            )

        except Exception:
            db.rollback()

            current_app.logger.exception(
                "Birthday gift settings update failed."
            )

            flash(
                "Could not save birthday gift settings. "
                "Please check the server log.",
                "danger"
            )

    # --------------------------------------------------
    # LOAD BIRTHDAY SETTINGS
    # --------------------------------------------------

    settings = query_one(
        """
        SELECT
            id,
            is_enabled,
            gift_product_id,
            gift_quantity,
            email_subject,
            greeting_message,
            updated_by
        FROM birthday_gift_settings
        WHERE id = 1
        """
    )

    # --------------------------------------------------
    # LOAD ACTIVE GIFT PRODUCTS
    # --------------------------------------------------

    products = query_all(
        """
        SELECT
            id,
            name,
            stock_quantity
        FROM products
        WHERE is_active = 1
        ORDER BY name ASC
        """
    )

    # --------------------------------------------------
    # LOAD RECENT BIRTHDAY CLAIMS
    # --------------------------------------------------

    claims = query_all(
        """
        SELECT
            bc.id,
            bc.user_id,
            bc.birthday_year,
            bc.gift_product_id,
            bc.product_name_snapshot,
            bc.gift_quantity,
            bc.status,
            bc.created_at,
            bc.ready_at,
            bc.dispatched_at,
            bc.delivered_at,
            bc.tracking_reference,
            bc.delivery_person_name,
            bc.delivery_partner_user_id,
            bc.assigned_at,
            bc.picked_up_at,
            bc.out_for_delivery_at,
            bc.arrived_at,
            bc.delivery_handover_verified_at,
            bc.recipient_name,
            bc.recipient_phone,
            bc.delivery_address,
            bc.admin_note,

            u.full_name,
            u.email,
            dp.full_name AS assigned_partner_name

        FROM birthday_gift_claims AS bc

        INNER JOIN users AS u
            ON u.id = bc.user_id

        LEFT JOIN users AS dp
            ON dp.id = bc.delivery_partner_user_id

        ORDER BY
            bc.created_at DESC,
            bc.id DESC

        LIMIT 100
        """
    )

    # Load recent birthday event history for administrators.
    birthday_event_history = query_all(
        """
        SELECT
            be.id,
            be.claim_id,
            be.event_type,
            be.description,
            be.created_at,
            u.full_name,
            u.email,
            bc.birthday_year,
            bc.tracking_reference,
            bc.delivery_person_name
        FROM birthday_gift_events AS be
        INNER JOIN birthday_gift_claims AS bc
            ON bc.id = be.claim_id
        INNER JOIN users AS u
            ON u.id = bc.user_id
        ORDER BY be.created_at DESC, be.id DESC
        LIMIT 300
        """
    )

    active_delivery_partners = query_all(
        """
        SELECT id, full_name, phone
        FROM users
        WHERE role='delivery_partner'
          AND is_active=1
        ORDER BY full_name ASC, id ASC
        """
    )

    # --------------------------------------------------
    # RENDER ADMIN PAGE
    # --------------------------------------------------

    return render_template(
        "admin/birthday_gifts.html",

        settings=settings,

        products=products,

        claims=claims,
        birthday_event_history=birthday_event_history,
        active_delivery_partners=active_delivery_partners,

        selected_product_id=(
            settings.get("gift_product_id")
            if settings else None
        )
    )



# ============================================================
# KIYARA AI - CUSTOMER-SCOPED PERSISTENT MEMORY
# ============================================================

def _kiyara_ai_conversation_id(user_id):
    """Return the one private long-lived AI conversation for this customer."""
    row = query_one(
        "SELECT id FROM kiyara_ai_conversations WHERE user_id=%s LIMIT 1",
        (user_id,)
    )
    if row:
        return int(row["id"])

    try:
        execute(
            "INSERT INTO kiyara_ai_conversations (user_id) VALUES (%s)",
            (user_id,)
        )
    except pymysql.err.IntegrityError:
        # Another request may have created the row at the same time.
        pass

    row = query_one(
        "SELECT id FROM kiyara_ai_conversations WHERE user_id=%s LIMIT 1",
        (user_id,)
    )
    if not row:
        raise RuntimeError("Could not initialize private KIYARA AI history.")
    return int(row["id"])


def _kiyara_ai_load_history(conversation_id, limit=8):
    rows = query_all(
        """SELECT role,content FROM kiyara_ai_messages
           WHERE conversation_id=%s
           ORDER BY id DESC LIMIT %s""",
        (conversation_id, int(limit))
    )
    return [
        {"role": row["role"], "content": row["content"]}
        for row in reversed(rows)
    ]


def _kiyara_ai_contains_sensitive_data(content):
    text = str(content or "")
    sensitive_terms = re.search(
        r"\b(password|passcode|otp|one[- ]time password|upi pin|pin number|cvv|cvc|card number|security code)\b",
        text, flags=re.IGNORECASE
    )
    long_number = re.search(r"(?<!\d)(?:\d[ -]?){12,19}(?!\d)", text)
    return bool(sensitive_terms or long_number)


def _kiyara_ai_save_message(conversation_id, role, content):
    if role not in ("user", "assistant"):
        raise ValueError("Invalid KIYARA AI message role.")
    content = str(content or "").strip()[:1200]
    if not content or _kiyara_ai_contains_sensitive_data(content):
        return
    execute(
        """INSERT INTO kiyara_ai_messages (conversation_id,role,content)
           VALUES (%s,%s,%s)""",
        (conversation_id, role, content)
    )
    execute(
        "UPDATE kiyara_ai_conversations SET updated_at=NOW() WHERE id=%s",
        (conversation_id,)
    )


def _kiyara_ai_load_memories(user_id, limit=20):
    return query_all(
        """SELECT id,memory_text FROM kiyara_ai_memories
           WHERE user_id=%s ORDER BY updated_at DESC,id DESC LIMIT %s""",
        (user_id, int(limit))
    )


# ============================================================
# KIYARA AI - CUSTOMER CHAT API
# ============================================================



@app.get("/api/kiyara/history")
@login_required
def kiyara_ai_history():
    """Return only the authenticated customer's own recent KIYARA chat."""
    if not g.user or g.user.get("role") != "customer":
        return jsonify({"success": False, "message": "KIYARA AI is available only for customers."}), 403
    try:
        conversation_id = _kiyara_ai_conversation_id(g.user["id"])
        rows = query_all(
            """SELECT role,content,created_at FROM kiyara_ai_messages
               WHERE conversation_id=%s ORDER BY id DESC LIMIT 30""",
            (conversation_id,)
        )
        rows.reverse()
        return jsonify({
            "success": True,
            "messages": [
                {"role": row["role"], "content": row["content"]}
                for row in rows
            ]
        })
    except Exception:
        current_app.logger.exception("KIYARA AI history load failed.")
        return jsonify({"success": False, "message": "Chat history is temporarily unavailable."}), 500


@app.post("/api/kiyara/chat")
@login_required
def kiyara_ai_chat():
    """Customer-only local AI with verified catalog and own-account read views."""
    if not g.user or g.user.get("role") != "customer":
        return jsonify({"success": False, "message": "KIYARA AI is available only for customers."}), 403

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"success": False, "message": "Please send a valid chat message."}), 400
    message = payload.get("message")
    if not isinstance(message, str):
        return jsonify({"success": False, "message": "Please enter a message."}), 400
    message = message.strip()
    if not message or len(message) > 1200:
        return jsonify({"success": False, "message": "Please enter a message up to 1200 characters."}), 400

    # Conversation history is loaded from the database using the authenticated
    # session user. Client-supplied history is deliberately not trusted.
    history = []
    raw_page_context = payload.get("page", "")
    page_context = raw_page_context[:160] if isinstance(raw_page_context, str) and raw_page_context.startswith("/") and not raw_page_context.startswith("//") else ""
    raw_context_ids = payload.get("context_products", [])
    context_ids = []
    if isinstance(raw_context_ids, list):
        for raw_id in raw_context_ids[:12]:
            try:
                parsed_id = int(raw_id)
                if parsed_id > 0 and parsed_id not in context_ids:
                    context_ids.append(parsed_id)
            except (TypeError, ValueError):
                continue
    user_id = g.user["id"]

    try:
        conversation_id = _kiyara_ai_conversation_id(user_id)
        history = _kiyara_ai_load_history(conversation_id, limit=8)
        _kiyara_ai_save_message(conversation_id, "user", message)
        memories = _kiyara_ai_load_memories(user_id, limit=20)
        memory_context = "\n".join(
            "- " + str(row.get("memory_text") or "")[:500]
            for row in memories if row.get("memory_text")
        )

        catalog = query_all("""
            SELECT p.id,p.name,p.slug,p.price,p.unit_label,p.package_type,
                   p.package_quantity,p.package_measure,p.stock_quantity,p.image_url,
                   p.short_description,p.description,c.name AS category_name,c.slug AS category_slug
            FROM products p INNER JOIN categories c ON c.id=p.category_id
            WHERE p.is_active=1 AND c.is_active=1
            ORDER BY p.is_featured DESC,p.name ASC LIMIT 500
        """)
        intent = detect_intent(message)
        category_slug = detect_category(message)
        catalog_by_id = {int(p["id"]): p for p in catalog}
        context_products = [catalog_by_id[pid] for pid in context_ids if pid in catalog_by_id]
        matched_products = match_products(message, catalog, category_slug=category_slug)
        if intent in ("price", "stock", "add_to_cart") and not matched_products and context_products:
            ordinal_match = re.search(r"\b(first|1st|second|2nd|third|3rd)\b", message.casefold())
            ordinal_map = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2}
            if ordinal_match:
                index = ordinal_map[ordinal_match.group(1)]
                matched_products = [context_products[index]] if index < len(context_products) else []
            elif len(context_products) == 1 or re.search(r"\b(it|this|that|its|their)\b", message.casefold()):
                matched_products = [context_products[0]]

        def ok(reply, source, **extra):
            # Save the assistant response only after the backend has produced it.
            _kiyara_ai_save_message(conversation_id, "assistant", reply)
            data = {"success": True, "reply": reply, "source": source, "products": []}
            data.update(extra)
            if extra.get("page_url"):
                data["navigate"] = bool(
                    extra.get("navigate") or re.search(
                        r"\b(?:open|go to|take me to|navigate to)\b",
                        message.casefold()
                    )
                )
            return jsonify(data)

        # Checkout confirmation is customer-scoped, short-lived, and tied
        # to a fresh fingerprint of the customer's current cart.
        def checkout_cart_snapshot():
            own_cart = query_one(
                "SELECT id FROM carts WHERE user_id=%s",
                (user_id,)
            )
            if not own_cart:
                return [], "", Decimal("0.00")

            rows = query_all("""
                SELECT ci.id AS item_id, ci.product_id, ci.quantity,
                       p.name, p.price, p.stock_quantity, p.is_active,
                       p.package_type, p.package_quantity, p.package_measure
                FROM cart_items ci
                INNER JOIN products p ON p.id=ci.product_id
                WHERE ci.cart_id=%s
                ORDER BY ci.id ASC
            """, (own_cart["id"],))

            fingerprint_rows = []
            subtotal = Decimal("0.00")
            for row in rows:
                quantity = int(row.get("quantity") or 0)
                price = Decimal(str(row.get("price") or 0))
                subtotal += price * quantity
                fingerprint_rows.append({
                    "item_id": int(row["item_id"]),
                    "product_id": int(row["product_id"]),
                    "quantity": quantity,
                    "price": str(price),
                    "stock": int(row.get("stock_quantity") or 0),
                    "active": int(row.get("is_active") or 0)
                })

            fingerprint = hashlib.sha256(
                json.dumps(
                    fingerprint_rows,
                    sort_keys=True,
                    separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()

            return rows, fingerprint, subtotal

        pending_checkout = session.get("kiyara_checkout_confirmation")
        yes_reply = bool(re.fullmatch(
            r"\s*(?:yes|y|yeah|yep|sure|okay|ok|proceed|avunu|sare|haan)(?:[\s,]+(?:cash\s+on\s+delivery|cod|razorpay|online|card|upi))?\s*[.!]?\s*",
            message,
            flags=re.IGNORECASE
        ))
        no_reply = bool(re.fullmatch(
            r"\s*(?:no|n|nope|cancel|stop|vaddu|kaadu|ledu|nahi)\s*[.!]?\s*",
            message,
            flags=re.IGNORECASE
        ))

        if isinstance(pending_checkout, dict) and (yes_reply or no_reply):
            if (
                pending_checkout.get("user_id") != int(user_id)
                or int(pending_checkout.get("expires_at") or 0) < int(time.time())
            ):
                session.pop("kiyara_checkout_confirmation", None)
                return ok(
                    "That checkout confirmation has expired. Please say 'proceed to checkout' again.",
                    "checkout_confirmation_expired"
                )

            if no_reply:
                session.pop("kiyara_checkout_confirmation", None)
                return ok(
                    "No problem. I've cancelled opening checkout. Your cart is unchanged.",
                    "checkout_cancelled"
                )

            current_rows, current_fingerprint, current_subtotal = checkout_cart_snapshot()
            if (
                not current_rows
                or current_fingerprint != pending_checkout.get("fingerprint")
            ):
                session.pop("kiyara_checkout_confirmation", None)
                return ok(
                    "Your cart has changed since I showed the summary. Please say 'proceed to checkout' again so I can review the latest cart.",
                    "checkout_cart_changed"
                )

            session.pop("kiyara_checkout_confirmation", None)
            return ok(
                "Confirmed. I'm opening your existing secure checkout page. Please review your delivery address, order total and payment method there. No order has been placed yet.",
                "checkout_opened",
                page_url=url_for("checkout"),
                navigate=True
            )

        if intent == "checkout_start":
            cart_rows, fingerprint, subtotal = checkout_cart_snapshot()
            if not cart_rows:
                session.pop("kiyara_checkout_confirmation", None)
                return ok(
                    "Your cart is empty. Add products to your cart before proceeding to checkout.",
                    "checkout_empty_cart",
                    page_url=url_for("cart")
                )

            session["kiyara_checkout_confirmation"] = {
                "user_id": int(user_id),
                "fingerprint": fingerprint,
                "expires_at": int(time.time()) + 300
            }

            summary_lines = []
            for row in cart_rows:
                name = str(row.get("name") or "Product")
                quantity = int(row.get("quantity") or 0)
                package_parts = [
                    str(row.get("package_quantity") or "").strip(),
                    str(row.get("package_measure") or "").strip(),
                    str(row.get("package_type") or "").strip()
                ]
                package = " ".join(part for part in package_parts if part)
                label = f"{name} ({package})" if package else name
                line_total = Decimal(str(row.get("price") or 0)) * quantity
                summary_lines.append(
                    f"- {label} x {quantity} = Rs. {line_total:.2f}"
                )

            reply = (
                "Here is your current cart:\n"
                + "\n".join(summary_lines)
                + f"\nItem subtotal: Rs. {subtotal:.2f}"
                + "\n\nWould you like me to open the checkout page? "
                  "Reply Yes or No. This confirmation expires in 5 minutes. "
                  "No order or payment will be created by your reply."
            )
            return ok(reply, "checkout_confirmation_requested")

        # Answer identity questions only from the authenticated customer's profile.
        identity_question = bool(re.search(
            r"\b(?:what is my name|what's my name|who am i|tell me my name|do you know my name)\b",
            message.casefold()
        )) or bool(re.search(
            r"\b(?:naa|na) peru enti\b",
            message,
            flags=re.IGNORECASE
        ))
        if identity_question:
            customer_name = str(g.user.get("full_name") or "").strip()
            if customer_name:
                reply = f"Your name on your KIYARA account is {customer_name}."
            else:
                reply = "I couldn't find a name registered on your KIYARA account."
            return ok(reply, "verified_customer_identity")

        # Explicit memory controls. KIYARA never silently promotes chat details
        # into long-term memory; the customer must say "remember".
        remember_match = re.match(
            r"^\s*(?:please\s+)?remember(?:\s+that)?\s+(.+?)\s*[.!]?\s*$",
            message, flags=re.IGNORECASE
        )
        forget_all = bool(re.search(
            r"\b(forget|clear|delete)\b.{0,35}\b(all|everything|my memories|what you remember)\b|\bforget everything\b",
            message, flags=re.IGNORECASE
        ))
        forget_match = re.match(
            r"^\s*(?:please\s+)?forget(?:\s+that)?\s+(.+?)\s*[.!]?\s*$",
            message, flags=re.IGNORECASE
        )

        if forget_all:
            execute("DELETE FROM kiyara_ai_memories WHERE user_id=%s", (user_id,))
            return ok("I cleared the long-term details you asked KIYARA to remember. Your chat history remains available unless you ask to clear it too.", "customer_memory_control")

        if re.search(r"\b(what do you remember|show my saved memories|list my memories|what have you remembered)\b", message, flags=re.IGNORECASE):
            saved = [str(row.get("memory_text") or "") for row in memories if row.get("memory_text")]
            reply = "Here are the details you asked me to remember:\n" + "\n".join("- " + item for item in saved) if saved else "You haven't asked me to save any long-term preferences yet."
            return ok(reply, "customer_memory_control")

        if forget_match and forget_match.group(1).strip():
            phrase = forget_match.group(1).strip()[:300]
            execute(
                "DELETE FROM kiyara_ai_memories WHERE user_id=%s AND LOCATE(%s,memory_text)>0",
                (user_id, phrase)
            )
            return ok("I removed any saved memory matching that detail. If it was phrased differently, tell me the exact detail to remove.", "customer_memory_control")

        if remember_match and remember_match.group(1).strip():
            memory_text = remember_match.group(1).strip()[:500]
            if _kiyara_ai_contains_sensitive_data(memory_text):
                return ok("For your safety, I cannot save passwords, OTPs, PINs, card details or other payment secrets in KIYARA memory.", "customer_memory_control")
            execute(
                """INSERT INTO kiyara_ai_memories (user_id,memory_text)
                   VALUES (%s,%s)""",
                (user_id, memory_text)
            )
            return ok("I saved that preference for your future KIYARA chats. You can ask me to forget it anytime.", "customer_memory_control")

        if intent == "cart_view":
            own_cart = query_one("SELECT id FROM carts WHERE user_id=%s", (user_id,))
            if not own_cart:
                return ok("Your cart is currently empty.", "verified_customer_cart", cart={"items": [], "item_count": 0, "subtotal": 0.0})
            cart_rows = query_all("""
                SELECT ci.id AS item_id,ci.product_id,ci.quantity,p.name,p.slug,p.price,p.unit_label,
                       p.package_type,p.package_quantity,p.package_measure,p.image_url,p.stock_quantity,
                       (ci.quantity*p.price) AS line_total
                FROM cart_items ci INNER JOIN products p ON p.id=ci.product_id
                WHERE ci.cart_id=%s ORDER BY ci.added_at DESC
            """, (own_cart["id"],))
            cart_items=[]; subtotal=Decimal("0.00")
            for item in cart_rows:
                line=Decimal(str(item.get("line_total") or 0)); subtotal += line
                cart_items.append({"item_id":int(item["item_id"]),"product_id":int(item["product_id"]),
                    "name":str(item.get("name") or ""),"slug":str(item.get("slug") or ""),
                    "quantity":int(item.get("quantity") or 0),"price":float(item.get("price") or 0),
                    "line_total":float(line),"unit_label":str(item.get("unit_label") or ""),
                    "package_type":str(item.get("package_type") or ""),"package_quantity":item.get("package_quantity"),
                    "package_measure":str(item.get("package_measure") or ""),"image_url":str(item.get("image_url") or ""),
                    "stock":int(item.get("stock_quantity") or 0)})
            reply=f"I found {len(cart_items)} item(s) in your cart. Your item subtotal is Rs. {subtotal:.2f}." if cart_items else "Your cart is currently empty."
            return ok(reply,"verified_customer_cart",cart={"items":cart_items,"item_count":len(cart_items),"subtotal":float(subtotal)},page_url=url_for("cart"))

        if intent == "wishlist_view":
            own_wishlist=query_one("SELECT id FROM wishlists WHERE user_id=%s",(user_id,))
            rows=[]
            if own_wishlist:
                rows=query_all("""SELECT p.id,p.name,p.slug,p.price,p.unit_label,p.image_url,p.stock_quantity
                    FROM wishlist_items wi JOIN products p ON p.id=wi.product_id
                    WHERE wi.wishlist_id=%s AND p.is_active=1 ORDER BY wi.created_at DESC LIMIT 30""",(own_wishlist["id"],))
            if not rows:
                return ok("Your wishlist is currently empty.","verified_customer_wishlist",page_url=url_for("wishlist"))
            names=[str(x.get("name") or "Product") for x in rows]
            return ok("Your saved products: " + ", ".join(names[:15]),"verified_customer_wishlist",page_url=url_for("wishlist"))

        if intent in ("orders_view","order_track"):
            rows=query_all("""SELECT id,order_number,placed_at,total_amount,status,payment_status
                FROM orders WHERE user_id=%s ORDER BY placed_at DESC LIMIT 10""",(user_id,))
            if not rows:
                return ok("I couldn't find any orders on your account yet.","verified_customer_orders",page_url=url_for("my_orders"))
            summaries=[]
            for row in rows:
                summaries.append(f"{row.get('order_number') or ('Order '+str(row.get('id')))} â€” {row.get('status') or 'Status unavailable'}; payment: {row.get('payment_status') or 'not available'}; total Rs. {Decimal(str(row.get('total_amount') or 0)):.2f}")
            lead="Here are your latest orders and their current recorded statuses:" if intent=="orders_view" else "Here are your latest orders. Tell me the order number if you want me to focus on one:"
            return ok(lead+"\n"+"\n".join(summaries),"verified_customer_orders",page_url=url_for("my_orders"))

        if intent == "subscriptions_view":
            rows=query_all("SELECT * FROM subscription_plans WHERE user_id=%s ORDER BY created_at DESC LIMIT 10",(user_id,))
            if not rows:
                return ok("You don't have any subscriptions yet. You can create one from the subscriptions page.","verified_customer_subscriptions",page_url=url_for("subscriptions"))
            summaries=[]
            for row in rows:
                number=row.get("subscription_number") or row.get("id")
                summaries.append(f"{number}: {row.get('status','status unavailable')}; {row.get('frequency','frequency unavailable')}; {row.get('start_date','')} to {row.get('end_date','')}; total Rs. {Decimal(str(row.get('total_amount') or 0)):.2f}")
            return ok("Your subscriptions:\n"+"\n".join(summaries),"verified_customer_subscriptions",page_url=url_for("subscriptions"))

        if intent == "offers_view":
            offers=query_all("""SELECT * FROM offers WHERE is_active=1 AND archived_at IS NULL
                AND (starts_at IS NULL OR starts_at<=NOW()) AND (ends_at IS NULL OR ends_at>=NOW())
                ORDER BY created_at DESC LIMIT 20""")
            coupons=query_all("""SELECT code,discount_type,discount_value,min_order_amount,max_discount,ends_at
                FROM coupons WHERE is_active=1 AND (starts_at IS NULL OR starts_at<=NOW())
                AND (ends_at IS NULL OR ends_at>=NOW()) AND (usage_limit IS NULL OR used_count<usage_limit)
                ORDER BY created_at DESC LIMIT 20""")
            lines=[]
            for offer in offers:
                label=offer.get("title") or offer.get("name") or offer.get("offer_name") or ("Offer #"+str(offer.get("id")))
                detail=offer.get("description") or offer.get("offer_type") or "Active offer"
                lines.append(f"{label}: {detail}")
            for coupon in coupons:
                lines.append(f"Coupon {coupon.get('code')}: {coupon.get('discount_value')} {coupon.get('discount_type')} discount")
            return ok("Current active offers and coupons:\n"+"\n".join(lines) if lines else "There are no active offers or coupons right now.","verified_active_offers",page_url=url_for("customer_offers"))

        if intent == "notifications_view":
            rows=query_all("""SELECT title,message,is_read,created_at FROM notifications
                WHERE user_id=%s ORDER BY created_at DESC LIMIT 10""",(user_id,))
            if not rows:
                return ok("You don't have any notifications yet.","verified_customer_notifications",page_url=url_for("notifications"))
            lines=[f"{'Unread' if not row.get('is_read') else 'Read'}: {row.get('title') or 'Notification'} â€” {row.get('message') or ''}" for row in rows]
            return ok("Your latest notifications:\n"+"\n".join(lines),"verified_customer_notifications",page_url=url_for("notifications"))

        if intent == "addresses_view":
            rows=query_all("""SELECT recipient_name,phone,address_line1,city,state,postal_code,address_type,is_default
                FROM addresses WHERE user_id=%s ORDER BY is_default DESC,id DESC LIMIT 10""",(user_id,))
            if not rows:
                return ok("You don't have a saved delivery address yet. Please add one in your profile.","verified_customer_addresses",page_url=url_for("profile"))
            lines=[f"{r.get('recipient_name') or 'Address'}: {r.get('address_line1') or ''}, {r.get('city') or ''}, {r.get('state') or ''} {r.get('postal_code') or ''}{' (default)' if r.get('is_default') else ''}" for r in rows]
            return ok("Your saved delivery addresses:\n"+"\n".join(lines),"verified_customer_addresses",page_url=url_for("profile"))

        if intent == "birthday_view":
            customer=query_one("SELECT date_of_birth,email FROM users WHERE id=%s",(user_id,))
            today=datetime.now(ZoneInfo("Asia/Kolkata")).date()
            claim=query_one("""SELECT status,product_name_snapshot,gift_quantity,tracking_reference,ready_at,dispatched_at,delivered_at
                FROM birthday_gift_claims WHERE user_id=%s AND birthday_year=%s LIMIT 1""",(user_id,today.year))
            settings=query_one("SELECT is_enabled FROM birthday_gift_settings WHERE id=1")
            dob=customer.get("date_of_birth") if customer else None
            is_today=bool(dob and dob.month==today.month and dob.day==today.day)
            if claim:
                reply=f"Your {today.year} birthday gift claim status is {claim.get('status')}."
                if claim.get("tracking_reference"):
                    reply += f" Tracking reference: {claim['tracking_reference']}."
                if claim.get("delivered_at"):
                    reply += f" Delivered at: {claim['delivered_at']}."
            elif is_today and settings and settings.get("is_enabled") and customer.get("email"):
                reply="Your registered birthday is today and the birthday programme is enabled. Please open the Birthday Gift page to review eligibility and complete the official claim process. I won't submit a claim or handle OTPs in chat."
            elif dob:
                reply="I checked your registered birthday and this year's claim. You are not currently eligible to claim through the birthday programme. Please review the Birthday Gift page for details."
            else:
                reply="A date of birth is not registered on your profile, so I can't verify birthday gift eligibility. Please review your profile settings."
            return ok(reply,"verified_customer_birthday",page_url=url_for("customer_birthday_gift"))

        if intent == "profile_view":
            return ok("You can review or update your personal profile using the Profile page. Changes to personal details must be completed and confirmed there.","customer_navigation",page_url=url_for("profile"))

        direct_answer=build_database_reply(message,catalog,context_products=matched_products)
        if intent=="list":
            if category_slug:
                matched_products=match_products(message,catalog,category_slug=category_slug)
            else:
                # Prefer a typo-tolerant product-name match for phrases such as "show me seets".
                # A generic catalog request still returns the full active catalog.
                matched_products=match_products(message,catalog) or catalog
        elif intent in ("price","stock","add_to_cart"):
            matched_products=matched_products or match_products(message,catalog,category_slug=category_slug)

        product_cards=[]
        for product in matched_products[:12]:
            product_cards.append({"id":int(product["id"]),"name":str(product.get("name") or ""),
                "slug":str(product.get("slug") or ""),"category":str(product.get("category_name") or ""),
                "price":float(product.get("price") or 0),"unit_label":str(product.get("unit_label") or ""),
                "package_type":str(product.get("package_type") or ""),"package_quantity":product.get("package_quantity"),
                "package_measure":str(product.get("package_measure") or ""),"stock":int(product.get("stock_quantity") or 0),
                "image_url":str(product.get("image_url") or ""),"short_description":str(product.get("short_description") or "")})

        if direct_answer is not None:
            return ok(direct_answer,"verified_database",products=product_cards)
        try:
            answer=generate_reply(
                message, products=matched_products, history=history,
                page_context=page_context, memory_context=memory_context
            )
            return ok(answer,"local_ai",products=[])
        except RuntimeError as exc:
            current_app.logger.warning(
                "KIYARA conversational AI unavailable; using safe fallback: %s",
                str(exc)
            )
            language = detect_language(message)
            if language == "te":
                fallback = (
                    'à°•à±à°·à°®à°¿à°‚à°šà°‚à°¡à°¿, KIYARA AI à°¸à°‚à°­à°¾à°·à°£ à°¸à±‡à°µ à°ªà±à°°à°¸à±à°¤à±à°¤à°‚ à°…à°‚à°¦à±à°¬à°¾à°Ÿà±à°²à±‹ à°²à±‡à°¦à±. à°…à°¯à°¿à°¤à±‡ à°®à±€ cart, products, orders à°®à°°à°¿à°¯à± checkout à°µà°¿à°µà°°à°¾à°²à°¨à± website à°²à±‹ à°šà±‚à°¡à°µà°šà±à°šà±. à°®à±€ order à°²à±‡à°¦à°¾ payment à°ªà±‚à°°à±à°¤à°¯à°¿à°‚à°¦à°¨à°¿ à°¨à±‡à°¨à± à°¨à°¿à°°à±à°§à°¾à°°à°¿à°‚à°šà°²à±‡à°¨à±. à°¦à°¯à°šà±‡à°¸à°¿ My Orders à°²à±‡à°¦à°¾ Checkout à°ªà±‡à°œà±€à°²à±‹ verify à°šà±‡à°¯à°‚à°¡à°¿.'
                )
            elif language == "hi":
                fallback = (
                    "Maaf kijiye, KIYARA AI chat service abhi available nahi hai. "
                    "Aap website par cart, products, orders aur checkout dekh sakte hain. "
                    "Main order ya payment complete hone ki pushti nahi kar sakti. "
                    "Kripya My Orders ya Checkout page par verify karein."
                )
            else:
                fallback = (
                    "Sorry, KIYARA's conversational AI is temporarily unavailable. "
                    "You can still use the website to view your cart, products, orders "
                    "and checkout. I cannot confirm that an order or payment is complete. "
                    "Please verify it on the My Orders or Checkout page."
                )
            return ok(fallback, "local_ai_fallback", products=[])

    except RuntimeError as exc:
        current_app.logger.warning("KIYARA local AI unavailable: %s",str(exc))
        return jsonify({"success":False,"message":"Local AI is temporarily unavailable. Please try again."}),503
    except Exception:
        current_app.logger.exception("KIYARA AI request failed.")
        return jsonify({"success":False,"message":"Sorry, KIYARA AI is temporarily unavailable."}),500


# ============================================================
# RUN APPLICATION
# ============================================================

if __name__ == "__main__":

    app.run(
        host=os.getenv(
            "FLASK_HOST",
            "127.0.0.1"
        ),

        port=int(
            os.getenv("PORT", "5000")
        ),

        debug=(
            os.getenv("FLASK_DEBUG", "1") == "1"
        ),
    )

# ============================================================
# BIRTHDAY AUTOMATION COMMAND (IDEMPOTENT OFFER PROCESSOR)
# ============================================================

@app.cli.command("birthday-process")
@click.option("--send", "send_emails", is_flag=True, help="Create birthday offers and send greeting emails.")
def birthday_process_command(send_emails=False):
    """Preview birthdays by default; send offers only with explicit safety gates."""
    from flask import current_app

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    automation_enabled = os.getenv("BIRTHDAY_AUTOMATION_ENABLED", "0").strip() == "1"
    public_base_url = (
        os.getenv("BIRTHDAY_PUBLIC_BASE_URL")
        or os.getenv("PUBLIC_BASE_URL")
        or ""
    ).strip().rstrip("/")

    if send_emails and not automation_enabled:
        raise click.ClickException(
            "Sending is blocked. Set BIRTHDAY_AUTOMATION_ENABLED=1 only after explicit owner approval."
        )
    if send_emails and not public_base_url:
        raise click.ClickException(
            "Set BIRTHDAY_PUBLIC_BASE_URL to the local/public site base URL before sending offers."
        )

    settings = query_one(
        """SELECT is_enabled, gift_product_id, gift_quantity,
                  email_subject, greeting_message
           FROM birthday_gift_settings WHERE id=1"""
    )
    print("KIYARA BIRTHDAY PROCESS | IST:", today.isoformat())
    print("Send mode:", bool(send_emails))
    print("Automation environment enabled:", automation_enabled)

    if not settings or not settings.get("is_enabled"):
        print("Birthday programme is disabled. No offers or emails processed.")
        return

    product_id = settings.get("gift_product_id")
    quantity = int(settings.get("gift_quantity") or 0)
    if not product_id or quantity < 1:
        raise click.ClickException("Birthday gift settings are incomplete.")

    product = query_one(
        "SELECT id,name,stock_quantity,is_active FROM products WHERE id=%s",
        (product_id,)
    )
    if not product or not product.get("is_active"):
        raise click.ClickException("Configured birthday gift product is unavailable.")

    customers = query_all(
        """SELECT id,full_name,email,date_of_birth
           FROM users
           WHERE role='customer' AND is_active=1
             AND email IS NOT NULL AND TRIM(email) <> ''
             AND date_of_birth IS NOT NULL
             AND MONTH(date_of_birth)=%s AND DAY(date_of_birth)=%s
           ORDER BY id""",
        (today.month, today.day)
    )
    print("Matching active customers:", len(customers))

    if not send_emails:
        print("DRY RUN ONLY: no claims created, no emails sent, no stock changed.")
        for customer in customers:
            existing = query_one(
                """SELECT id,status,offer_sent_at FROM birthday_gift_claims
                   WHERE user_id=%s AND birthday_year=%s""",
                (customer["id"], today.year)
            )
            if existing:
                print(f"Customer #{customer['id']}: existing claim #{existing['id']} ({existing['status']}); offer sent={bool(existing['offer_sent_at'])}")
            else:
                print(f"Customer #{customer['id']}: candidate for gift offer review")
        return

    sent_count = 0
    skipped_count = 0
    failed_count = 0
    db = get_db()

    for customer_row in customers:
        claim_id = None
        should_send = False
        try:
            # Lock one customer at a time so duplicate scheduler instances cannot
            # create duplicate claims for the same customer/year.
            with db.cursor() as cur:
                cur.execute(
                    "SELECT id,full_name,email,date_of_birth,is_active FROM users WHERE id=%s FOR UPDATE",
                    (customer_row["id"],)
                )
                customer = cur.fetchone()
                if not customer or not customer["is_active"]:
                    db.rollback()
                    skipped_count += 1
                    continue
                dob = customer.get("date_of_birth")
                if not dob or (dob.month, dob.day) != (today.month, today.day) or not customer.get("email"):
                    db.rollback()
                    skipped_count += 1
                    continue

                cur.execute(
                    """SELECT is_enabled,gift_product_id,gift_quantity,email_subject,greeting_message
                       FROM birthday_gift_settings WHERE id=1 FOR UPDATE"""
                )
                current_settings = cur.fetchone()
                if not current_settings or not current_settings["is_enabled"]:
                    db.rollback()
                    print("Programme disabled during processing; stopping safely.")
                    break

                current_product_id = current_settings.get("gift_product_id")
                current_quantity = int(current_settings.get("gift_quantity") or 0)
                if not current_product_id or current_quantity < 1:
                    db.rollback()
                    skipped_count += 1
                    continue

                cur.execute(
                    """SELECT id,name,stock_quantity,is_active FROM products
                       WHERE id=%s AND is_active=1 FOR UPDATE""",
                    (current_product_id,)
                )
                current_product = cur.fetchone()
                if not current_product:
                    db.rollback()
                    skipped_count += 1
                    continue

                cur.execute(
                    """SELECT id,status,offer_sent_at,gift_product_id,gift_quantity
                       FROM birthday_gift_claims
                       WHERE user_id=%s AND birthday_year=%s FOR UPDATE""",
                    (customer["id"], today.year)
                )
                existing = cur.fetchone()

                if existing:
                    # Reuse every existing claim; never create a second claim.
                    # The shared greeting helper decides whether this customer
                    # already received the greeting for this birthday year.
                    claim_id = existing["id"]
                    should_send = True
                else:
                    # Soft-reserve inventory for outstanding offers so the system
                    # never emails more offers than available stock can cover.
                    cur.execute(
                        """SELECT COALESCE(SUM(gift_quantity),0) AS reserved
                           FROM birthday_gift_claims
                           WHERE birthday_year=%s AND gift_product_id=%s
                             AND status IN ('offered','otp_pending')""",
                        (today.year, current_product_id)
                    )
                    reserved = int(cur.fetchone()["reserved"] or 0)
                    available_for_offer = int(current_product["stock_quantity"]) - reserved
                    if available_for_offer < current_quantity:
                        db.rollback()
                        skipped_count += 1
                        print(f"Customer #{customer['id']}: skipped; insufficient uncommitted gift stock.")
                        continue

                    cur.execute(
                        """INSERT INTO birthday_gift_claims
                           (user_id,birthday_year,gift_product_id,product_name_snapshot,
                            gift_quantity,status,offer_sent_at)
                           VALUES (%s,%s,%s,%s,%s,'offered',NULL)""",
                        (customer["id"], today.year, current_product_id,
                         current_product["name"], current_quantity)
                    )
                    claim_id = cur.lastrowid
                    cur.execute(
                        """INSERT INTO birthday_gift_events
                           (claim_id,actor_user_id,event_type,description)
                           VALUES (%s,NULL,'offer_prepared','Birthday gift offer prepared by daily automation.')""",
                        (claim_id,)
                    )
                    should_send = True
            db.commit()

            if not should_send or not claim_id:
                continue

            claim_status = existing["status"] if existing else "offered"

            # Shared helper handles the one-per-customer/year tracking,
            # PDF creation, claim-specific link and email delivery.
            greeting_sent = _send_birthday_greeting_once(
                customer["id"],
                source="scheduler",
            )

            if not greeting_sent:
                skipped_count += 1
                print(
                    f"Customer #{customer['id']}: greeting not sent "
                    "(already sent, reserved, or requires manual review)."
                )
                continue

            # Only an outstanding offered claim receives offer_sent_at
            # and an offer_sent event. Delivered/other claims stay untouched.
            with db.cursor() as cur:
                cur.execute(
                    """UPDATE birthday_gift_claims SET offer_sent_at=%s
                       WHERE id=%s AND status='offered' AND offer_sent_at IS NULL""",
                    (
                        datetime.now(ZoneInfo("Asia/Kolkata")).replace(tzinfo=None),
                        claim_id,
                    ),
                )
                if cur.rowcount == 1:
                    cur.execute(
                        """INSERT INTO birthday_gift_events
                           (claim_id,actor_user_id,event_type,description)
                           VALUES (%s,NULL,'offer_sent',
                           'Birthday greeting email and PDF sent successfully.')""",
                        (claim_id,),
                    )

            db.commit()
            sent_count += 1
            try:
                _subscription_notify(
                    customer["id"],
                    "Happy Birthday from KIYARA Dairy!",
                    "Your personalized birthday wishes from KIYARA Dairy have been sent to your registered email address.",
                    "/birthday-gift",
                )
            except Exception:
                current_app.logger.exception(
                    "Birthday offer in-app notification failed for claim %s",
                    claim_id,
                )
            print(f"Birthday email sent to customer #{customer['id']} (claim #{claim_id}).")

        except Exception:
            db.rollback()
            failed_count += 1
            current_app.logger.exception(
                "Birthday offer processing failed for customer #%s / claim %s",
                customer_row.get("id"), claim_id
            )

    print("Birthday offer processing summary:")
    print("Emails sent:", sent_count)
    print("Skipped:", skipped_count)
    print("Failures:", failed_count)
    print("Stock deducted: NO (only successful OTP verification deducts stock)")


# ============================================================
# BIRTHDAY GIFT PREVIEW COMMAND (READ ONLY)
# ==============================================================

@app.cli.command("birthday-preview")
def birthday_preview_command():
    """
    Safely preview birthday gift eligibility.

    READ-ONLY COMMAND:
    - No emails sent.
    - No OTPs generated or sent.
    - No claims created.
    - No stock reserved or deducted.
    - No database records modified.
    """

    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()

    print("\n" + "=" * 55)
    print("          KIYARA DAIRY BIRTHDAY PREVIEW")
    print("=" * 55)

    print("Preview date (IST):", today.isoformat())

    try:
        # ------------------------------------------------
        # 1. Read birthday programme settings
        # ------------------------------------------------
        settings = query_one(
            """
            SELECT
                is_enabled,
                gift_product_id,
                gift_quantity
            FROM birthday_gift_settings
            WHERE id = 1
            """
        )

        if not settings:
            print("\nBirthday settings: NOT CONFIGURED")
            print("Programme status: DISABLED")
            print("No customers processed.")
            print("No database changes made.")
            print("=" * 55)
            return

        enabled = bool(settings.get("is_enabled"))

        print("Programme enabled:", enabled)
        print("Gift product ID:", settings.get("gift_product_id"))
        print("Gift quantity:", settings.get("gift_quantity"))

        if not enabled:
            print("\nPROGRAMME IS DISABLED.")
            print("No birthday offers will be processed.")
            print("No emails sent.")
            print("No OTPs sent.")
            print("No stock deducted.")
            print("No database changes made.")
            print("=" * 55)
            return

        # ------------------------------------------------
        # 2. Check selected gift product and stock
        # ------------------------------------------------
        product = None

        if settings.get("gift_product_id"):
            product = query_one(
                """
                SELECT
                    id,
                    name,
                    stock_quantity,
                    is_active
                FROM products
                WHERE id = %s
                """,
                (settings["gift_product_id"],)
            )

        if not product or not product.get("is_active"):
            print("\nWARNING: Selected gift product is unavailable.")
            print("Eligibility preview cannot be confirmed.")
            print("No database changes made.")
            print("=" * 55)
            return

        gift_quantity = int(settings.get("gift_quantity") or 0)

        print("Gift product:", product["name"])
        print("Available stock:", product["stock_quantity"])
        print("Required quantity per gift:", gift_quantity)

        if gift_quantity < 1:
            print("\nWARNING: Invalid gift quantity.")
            print("No customers processed.")
            print("=" * 55)
            return

        # ------------------------------------------------
        # 3. Find today's birthday customers
        # ------------------------------------------------
        customers = query_all(
            """
            SELECT
                u.id,
                u.full_name,
                u.date_of_birth,
                u.email,
                bc.id AS existing_claim_id,
                bc.status AS existing_claim_status
            FROM users u
            LEFT JOIN birthday_gift_claims bc
                ON bc.user_id = u.id
               AND bc.birthday_year = %s
            WHERE u.role = 'customer'
              AND u.is_active = 1
              AND u.date_of_birth IS NOT NULL
              AND MONTH(u.date_of_birth) = %s
              AND DAY(u.date_of_birth) = %s
            ORDER BY u.id
            """,
            (
                today.year,
                today.month,
                today.day
            )
        )

        print("\nToday's matching customers:", len(customers))

        eligible_count = 0
        existing_claim_count = 0
        insufficient_stock_count = 0

        # ------------------------------------------------
        # 4. Display eligibility without making changes
        # ------------------------------------------------
        for customer in customers:

            print("\n" + "-" * 45)
            print("Customer:", customer["full_name"])
            print("Customer ID:", customer["id"])
            print("DOB:", customer["date_of_birth"])

            if customer["existing_claim_id"]:
                existing_claim_count += 1

                print("Status: ALREADY HAS A CLAIM")
                print("Claim ID:", customer["existing_claim_id"])
                print(
                    "Claim status:",
                    customer["existing_claim_status"]
                )
                continue

            if int(product["stock_quantity"]) < gift_quantity:
                insufficient_stock_count += 1
                print("Status: INSUFFICIENT GIFT STOCK")
                continue

            eligible_count += 1
            print("Status: ELIGIBLE FOR ADMIN REVIEW")

        # ------------------------------------------------
        # 5. Summary
        # ------------------------------------------------
        print("\n" + "=" * 55)
        print("                PREVIEW SUMMARY")
        print("=" * 55)

        print("Total birthday customers:", len(customers))
        print("Eligible for review:", eligible_count)
        print("Already claimed:", existing_claim_count)
        print("Insufficient stock:", insufficient_stock_count)

        print("\nSAFETY CONFIRMATION:")
        print("Emails sent: NO")
        print("OTPs sent: NO")
        print("Claims created: NO")
        print("Stock reserved: NO")
        print("Stock deducted: NO")
        print("Database records modified: NO")

        print("\nREAD-ONLY PREVIEW COMPLETED.")
        print("=" * 55 + "\n")

    except Exception:
        current_app.logger.exception(
            "KIYARA birthday preview command failed."
        )
        print("\nBIRTHDAY PREVIEW FAILED.")
        print("Check the application logs for details.")
        raise
