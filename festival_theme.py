"""KIYARA Dairy festival theme administration.

Separate blueprint. Uses the existing Flask database connection.
Does not execute database migrations or send emails.
"""

from datetime import datetime
from zoneinfo import ZoneInfo
import threading
import time
from flask import (
    Blueprint, abort, current_app, flash, g,
    redirect, render_template, request, url_for
)

festival_theme_bp = Blueprint("festival_theme", __name__)

FESTIVALS = {
    "new_year": ("New Year", "new_year"),
    "sankranti": ("Sankranti", "sankranti"),
    "ugadi": ("Ugadi", "ugadi"),
    "holi": ("Holi", "holi"),
    "ramzan": ("Ramzan / Eid", "eid"),
    "diwali": ("Diwali", "diwali"),
    "dussehra": ("Dussehra", "dussehra"),
    "christmas": ("Christmas", "christmas"),
}


@festival_theme_bp.before_request
def require_admin():
    if not getattr(g, "user", None):
        return redirect(url_for("login"))

    if g.user.get("role") != "admin":
        abort(403)


_FESTIVAL_THEME_CACHE = {"expires": 0.0, "value": None}
_FESTIVAL_THEME_CACHE_LOCK = threading.Lock()
_FESTIVAL_THEME_CACHE_SECONDS = 60


def _invalidate_festival_theme_cache():
    """Immediately refresh the customer-facing festival theme."""
    with _FESTIVAL_THEME_CACHE_LOCK:
        _FESTIVAL_THEME_CACHE["value"] = None
        _FESTIVAL_THEME_CACHE["expires"] = 0.0


def _database():

    # Lazy import avoids circular imports while app.py loads.
    from app import get_db
    return get_db()



def get_active_festival_theme():
    """Return the highest-priority active festival for today's IST date.

    The short process-local cache avoids querying the campaign table
    on every customer page request. Missing migration tables fail closed.
    """
    now_monotonic = time.monotonic()

    with _FESTIVAL_THEME_CACHE_LOCK:
        if now_monotonic < _FESTIVAL_THEME_CACHE["expires"]:
            return _FESTIVAL_THEME_CACHE["value"]

        result = None
        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()

        try:
            with _database().cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id, festival_key, festival_name, theme_key,
                           start_date, end_date, priority
                    FROM festival_campaigns
                    WHERE status = 'active'
                      AND start_date <= %s
                      AND end_date >= %s
                    ORDER BY priority ASC, updated_at DESC, id DESC
                    LIMIT 1
                    """,
                    (today, today),
                )
                row = cursor.fetchone()

            if row:
                allowed_themes = {item[1] for item in FESTIVALS.values()}
                theme_key = row.get("theme_key")

                if theme_key in allowed_themes:
                    result = {
                        "id": row.get("id"),
                        "festival_key": row.get("festival_key"),
                        "festival_name": row.get("festival_name"),
                        "theme_key": theme_key,
                        "priority": row.get("priority"),
                    }

        except Exception:
            current_app.logger.warning(
                "Festival theme lookup unavailable; using normal website theme.",
                exc_info=True,
            )

        _FESTIVAL_THEME_CACHE["value"] = result
        _FESTIVAL_THEME_CACHE["expires"] = (
            now_monotonic + _FESTIVAL_THEME_CACHE_SECONDS
        )
        return result


@festival_theme_bp.get("/")
def admin_festival_themes():
    campaigns = []
    database_ready = True
    database_error = None

    try:
        with _database().cursor() as cursor:
            cursor.execute(
                """
                SELECT id, festival_key, festival_name, theme_key,
                       start_date, end_date, status, priority
                FROM festival_campaigns
                ORDER BY created_at DESC, id DESC
                LIMIT 100
                """
            )
            campaigns = cursor.fetchall()
    except Exception:
        database_ready = False
        database_error = (
            "Festival database tables are not available yet. "
            "The approved migration must be applied before saving campaigns."
        )
        current_app.logger.exception(
            "Festival admin page could not read campaign records."
        )

    return render_template(
        "admin/festivetheme.html",
        festivals=FESTIVALS,
        campaigns=campaigns,
        database_ready=database_ready,
        database_error=database_error,
    )


@festival_theme_bp.post("/create")
def create_festival_campaign():
    festival_key = (request.form.get("festival_key") or "").strip()
    start_text = (request.form.get("start_date") or "").strip()
    end_text = (request.form.get("end_date") or "").strip()

    if festival_key not in FESTIVALS:
        abort(400, "Invalid festival selection.")

    try:
        start_date = datetime.strptime(start_text, "%Y-%m-%d").date()
        end_date = datetime.strptime(end_text, "%Y-%m-%d").date()
    except ValueError:
        abort(400, "Please select valid festival dates.")

    if end_date < start_date:
        abort(400, "End date cannot be earlier than start date.")

    festival_name, theme_key = FESTIVALS[festival_key]
    db = _database()

    try:
        with db.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO festival_campaigns
                    (festival_key, festival_name, theme_key,
                     start_date, end_date, status, priority)
                VALUES (%s, %s, %s, %s, %s, 'draft', 100)
                """,
                (
                    festival_key, festival_name, theme_key,
                    start_date, end_date,
                ),
            )
        db.commit()
        flash("Festival campaign saved as draft. Preview it before activation.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Festival campaign creation failed.")
        flash("Campaign could not be saved. Check database migration status.", "danger")

    return redirect(url_for("festival_theme.admin_festival_themes"))


@festival_theme_bp.post("/<int:campaign_id>/activate")
def activate_festival_campaign(campaign_id):
    db = _database()

    try:
        with db.cursor() as cursor:
            cursor.execute(
                """
                UPDATE festival_campaigns
                SET status='active'
                WHERE id=%s AND status IN ('draft','active')
                  AND end_date >= start_date
                """,
                (campaign_id,),
            )
            changed = cursor.rowcount

        if changed != 1:
            db.rollback()
            flash("Campaign could not be activated. Check its status and dates.", "warning")
        else:
            db.commit()
            _invalidate_festival_theme_cache()
            flash("Festival campaign activated.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Festival campaign activation failed.")
        flash("Activation failed. Please check the database migration.", "danger")

    return redirect(url_for("festival_theme.admin_festival_themes"))


@festival_theme_bp.post("/<int:campaign_id>/deactivate")
def deactivate_festival_campaign(campaign_id):
    db = _database()

    try:
        with db.cursor() as cursor:
            cursor.execute(
                """
                UPDATE festival_campaigns
                SET status='cancelled'
                WHERE id=%s AND status IN ('draft','active')
                """,
                (campaign_id,),
            )
            changed = cursor.rowcount

        if changed == 1:
            db.commit()
            _invalidate_festival_theme_cache()
            flash("Festival campaign deactivated.", "success")
        else:
            db.rollback()
            flash("Campaign was not changed.", "warning")
    except Exception:
        db.rollback()
        current_app.logger.exception("Festival campaign deactivation failed.")
        flash("Deactivation failed.", "danger")

    return redirect(url_for("festival_theme.admin_festival_themes"))
