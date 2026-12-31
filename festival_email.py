"""KIYARA festival email consent, unsubscribe and delivery worker."""

import os
import ssl
import smtplib
import hmac
from datetime import datetime, timedelta
from email.message import EmailMessage
from zoneinfo import ZoneInfo

from flask import (
    Blueprint, current_app, g, request, redirect,
    url_for, flash, render_template_string
)
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired


IST = ZoneInfo("Asia/Kolkata")
MAX_ATTEMPTS = 5


def register_festival_email(app, db_getter):
    bp = Blueprint("festival_email", __name__)

    def db():
        return db_getter()

    def serializer():
        return URLSafeTimedSerializer(
            current_app.config["SECRET_KEY"],
            salt="festival-email-unsubscribe-v1"
        )

    def customer_only():
        user = getattr(g, "user", None)
        if not user:
            return redirect(url_for("login"))
        if user.get("role") != "customer":
            return redirect(url_for("admin_dashboard"))
        return None

    @bp.post("/settings/festival-email-consent")
    def update_consent():
        denied = customer_only()
        if denied:
            return denied

        user_id = int(g.user["id"])
        enabled = request.form.get("consent") == "yes"

        connection = db()
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT consent_status
                FROM festival_email_preferences
                WHERE user_id=%s
                """,
                (user_id,)
            )
            previous = cursor.fetchone()

            if enabled:
                cursor.execute(
                    """
                    INSERT INTO festival_email_preferences
                        (user_id, consent_status, consent_source,
                         consent_at, unsubscribed_at)
                    VALUES (%s, 'consented', 'customer_settings',
                            NOW(), NULL)
                    ON DUPLICATE KEY UPDATE
                        consent_status='consented',
                        consent_source='customer_settings',
                        consent_at=NOW(),
                        unsubscribed_at=NULL
                    """,
                    (user_id,)
                )
                flash("Festival email consent enabled.", "success")
            else:
                new_status = (
                    "unsubscribed"
                    if previous and previous.get("consent_status") == "consented"
                    else "not_consented"
                )
                cursor.execute(
                    """
                    INSERT INTO festival_email_preferences
                        (user_id, consent_status, consent_source,
                         unsubscribed_at)
                    VALUES (%s, %s, 'customer_settings',
                            IF(%s='unsubscribed', NOW(), NULL))
                    ON DUPLICATE KEY UPDATE
                        consent_status=VALUES(consent_status),
                        consent_source='customer_settings',
                        unsubscribed_at=VALUES(unsubscribed_at)
                    """,
                    (user_id, new_status, new_status)
                )
                flash("Festival emails are disabled.", "success")

        connection.commit()
        return redirect(url_for("customer_settings"))

    @bp.route("/festival-email/unsubscribe/<token>", methods=["GET", "POST"])
    def unsubscribe(token):
        try:
            payload = serializer().loads(token, max_age=365 * 24 * 60 * 60)
        except (BadSignature, SignatureExpired):
            return "This unsubscribe link is invalid or expired.", 400

        if request.method == "GET":
            return render_template_string("""
                <!doctype html>
                <html><head><title>KIYARA Email Preferences</title></head>
                <body style="font-family:Arial;max-width:560px;margin:60px auto;padding:20px">
                  <h2>KIYARA Dairy</h2>
                  <h3>Unsubscribe from festival emails?</h3>
                  <p>Confirm below to stop festival greeting emails.</p>
                  <form method="post">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    <button type="submit">Confirm unsubscribe</button>
                  </form>
                </body></html>
            """)

        user_id = payload.get("user_id")
        signed_email = payload.get("email", "")

        connection = db()
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT email FROM users WHERE id=%s",
                (user_id,)
            )
            user = cursor.fetchone()

            if not user or not hmac.compare_digest(
                str(user.get("email") or "").lower(),
                str(signed_email).lower()
            ):
                return "This unsubscribe link is no longer valid.", 400

            cursor.execute(
                """
                UPDATE festival_email_preferences
                SET consent_status='unsubscribed',
                    unsubscribed_at=NOW(),
                    consent_source='email_unsubscribe'
                WHERE user_id=%s
                """,
                (user_id,)
            )

        connection.commit()
        return """
        <h2>Unsubscribed successfully</h2>
        <p>You will no longer receive KIYARA festival greeting emails.</p>
        """

    def send_one(delivery):
        host = os.getenv("MAIL_SERVER", "smtp.gmail.com")
        port = int(os.getenv("MAIL_PORT", "587"))
        username = os.getenv("MAIL_USERNAME", "")
        password = os.getenv("MAIL_PASSWORD", "")
        sender = os.getenv("MAIL_DEFAULT_SENDER", username)
        use_ssl = os.getenv("MAIL_USE_SSL", "0") == "1" or port == 465

        if not username or not password or not sender:
            raise RuntimeError("Festival email SMTP settings are missing.")

        token = serializer().dumps({
            "user_id": int(delivery["user_id"]),
            "email": delivery["email_snapshot"]
        })

        base_url = os.getenv("FESTIVAL_PUBLIC_BASE_URL", "").rstrip("/")
        if not base_url.startswith("https://"):
            raise RuntimeError(
                "FESTIVAL_PUBLIC_BASE_URL must be configured as an HTTPS URL."
            )

        unsubscribe_path = url_for(
            "festival_email.unsubscribe",
            token=token,
            _external=False
        )
        unsubscribe_url = base_url + unsubscribe_path

        message = EmailMessage()
        message["Subject"] = "A festival greeting from KIYARA Dairy"
        message["From"] = sender
        message["To"] = delivery["email_snapshot"]
        message["List-Unsubscribe"] = f"<{unsubscribe_url}>"
        message.set_content(
            f"""Dear {delivery['customer_name_snapshot']},

Warm festival wishes from KIYARA Dairy!

May your celebrations be filled with happiness, health and sweetness.

Thank you for being part of the KIYARA family.

With warm wishes,
KIYARA Dairy

To stop festival greeting emails, visit:
{unsubscribe_url}
"""
        )

        if use_ssl:
            with smtplib.SMTP_SSL(
                host, port, context=ssl.create_default_context(), timeout=30
            ) as server:
                server.login(username, password)
                server.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=30) as server:
                server.ehlo()
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
                server.login(username, password)
                server.send_message(message)

    def process_deliveries():
        if os.getenv("FESTIVAL_EMAIL_AUTOMATION_ENABLED", "0") != "1":
            print("FESTIVAL EMAIL AUTOMATION DISABLED")
            return

        connection = db()
        today = datetime.now(IST).date()

        # Only explicitly consented active customers are queued.
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id
                FROM festival_campaigns
                WHERE status='active'
                  AND start_date = %s
                  AND end_date >= %s
                ORDER BY priority ASC, id ASC
                LIMIT 1
                """,
                (today, today)
            )
            campaign = cursor.fetchone()

            if not campaign:
                print("NO ACTIVE FESTIVAL CAMPAIGN")
                return

            campaign_id = campaign["id"]

            cursor.execute(
                """
                INSERT IGNORE INTO festival_email_deliveries
                    (campaign_id, user_id, customer_name_snapshot,
                     email_snapshot, status, next_attempt_at)
                SELECT %s, u.id, COALESCE(u.full_name, 'KIYARA Customer'),
                       u.email, 'pending', NOW()
                FROM users u
                INNER JOIN festival_email_preferences p
                    ON p.user_id=u.id
                WHERE u.role='customer'
                  AND u.is_active=1
                  AND u.email IS NOT NULL
                  AND TRIM(u.email) <> ''
                  AND p.consent_status='consented'
                """,
                (campaign_id,)
            )
        connection.commit()

        # Recover deliveries left in sending state by a crashed worker.
        with connection.cursor() as cursor:
            cursor.execute(
                """
                UPDATE festival_email_deliveries
                SET status=IF(attempt_count >= %s, 'failed', 'pending'),
                    next_attempt_at=NOW(),
                    last_error='Recovered stale sending attempt.'
                WHERE status='sending'
                  AND updated_at < DATE_SUB(NOW(), INTERVAL 30 MINUTE)
                """,
                (MAX_ATTEMPTS,)
            )
        connection.commit()

        # Process a limited batch on each Cron execution.
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, user_id, customer_name_snapshot, email_snapshot,
                       attempt_count
                FROM festival_email_deliveries
                WHERE campaign_id=%s
                  AND status IN ('pending','failed')
                  AND attempt_count < %s
                  AND (next_attempt_at IS NULL OR next_attempt_at <= NOW())
                ORDER BY id ASC
                LIMIT 25
                """,
                (campaign_id, MAX_ATTEMPTS)
            )
            deliveries = cursor.fetchall()

        for item in deliveries:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE festival_email_deliveries
                    SET status='sending',
                        attempt_count=attempt_count+1
                    WHERE id=%s
                      AND status IN ('pending','failed')
                      AND attempt_count < %s
                    """,
                    (item["id"], MAX_ATTEMPTS)
                )
                claimed = cursor.rowcount == 1
            connection.commit()

            if not claimed:
                continue

            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT u.email, u.is_active, u.role,
                               p.consent_status
                        FROM users u
                        INNER JOIN festival_email_preferences p
                            ON p.user_id=u.id
                        WHERE u.id=%s
                        """,
                        (item["user_id"],)
                    )
                    eligibility = cursor.fetchone()

                if (
                    not eligibility
                    or eligibility.get("role") != "customer"
                    or not eligibility.get("is_active")
                    or eligibility.get("consent_status") != "consented"
                    or (eligibility.get("email") or "").strip().lower()
                       != item["email_snapshot"].strip().lower()
                ):
                    with connection.cursor() as cursor:
                        cursor.execute(
                            """
                            UPDATE festival_email_deliveries
                            SET status='skipped',
                                last_error='Customer is no longer eligible or consented.'
                            WHERE id=%s
                            """,
                            (item["id"],)
                        )
                    connection.commit()
                    print("FESTIVAL EMAIL SKIPPED:", item["id"])
                    continue

                send_one(item)
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE festival_email_deliveries
                        SET status='sent', sent_at=NOW(),
                            last_error=NULL, next_attempt_at=NULL
                        WHERE id=%s
                        """,
                        (item["id"],)
                    )
                connection.commit()
                print("FESTIVAL EMAIL SENT:", item["id"])

            except Exception as exc:
                attempt = int(item["attempt_count"]) + 1
                delay_minutes = min(60 * (2 ** (attempt - 1)), 1440)
                next_status = "failed" if attempt >= MAX_ATTEMPTS else "pending"

                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        UPDATE festival_email_deliveries
                        SET status=%s,
                            last_error=%s,
                            next_attempt_at=%s
                        WHERE id=%s
                        """,
                        (
                            next_status,
                            str(exc)[:4000],
                            datetime.utcnow() + timedelta(minutes=delay_minutes),
                            item["id"]
                        )
                    )
                connection.commit()
                print("FESTIVAL EMAIL FAILED:", item["id"], str(exc)[:300])

        print("FESTIVAL EMAIL PROCESSOR FINISHED")

    @app.cli.command("festival-email-process")
    def festival_email_process_command():
        """Queue and process opted-in festival greeting emails."""
        process_deliveries()

    @app.context_processor
    def inject_festival_email_settings():
        from flask import request
        if request.endpoint != "customer_settings":
            return {}
        user = getattr(g, "user", None)
        if not user or user.get("role") != "customer":
            return {}
        try:
            with db().cursor() as cursor:
                cursor.execute(
                    "SELECT consent_status FROM festival_email_preferences WHERE user_id=%s",
                    (user["id"],)
                )
                preference = cursor.fetchone()
            return {
                "festival_email_consent": bool(
                    preference and preference.get("consent_status") == "consented"
                ),
                "festival_email_settings_available": True
            }
        except Exception:
            current_app.logger.warning("Festival email preferences are unavailable.")
            return {
                "festival_email_consent": False,
                "festival_email_settings_available": False
            }
    app.register_blueprint(bp)
    return process_deliveries
