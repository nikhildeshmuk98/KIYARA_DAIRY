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
                    SELECT c.id, c.festival_key, c.festival_name, c.theme_key,
                           c.start_date, c.end_date, c.priority,
                           m.gif_url, m.video_url, m.banner_url, m.festival_logo_url, m.festival_message
                    FROM festival_campaigns c
                    LEFT JOIN festival_campaign_media m
                      ON m.campaign_id = c.id
                    WHERE c.status = 'active'
                      AND c.start_date <= %s
                      AND c.end_date >= %s
                    ORDER BY c.priority ASC, c.updated_at DESC, c.id DESC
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
                        "gif_url": row.get("gif_url"),
                        "video_url": row.get("video_url"),
                        "banner_url": row.get("banner_url"),
                        "festival_logo_url": row.get("festival_logo_url"),
                        "festival_message": row.get("festival_message"),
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
                SELECT c.id, c.festival_key, c.festival_name, c.theme_key,
                       c.start_date, c.end_date, c.status, c.priority,
                       m.gif_url, m.video_url, m.banner_url, m.festival_logo_url, m.festival_message
                FROM festival_campaigns c
                LEFT JOIN festival_campaign_media m
                  ON m.campaign_id = c.id
                ORDER BY c.created_at DESC, c.id DESC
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


# ============================================================
# FESTIVAL MEDIA MANAGEMENT
# ============================================================

def _festival_campaign_is_draft(campaign_id):
    with _database().cursor() as cursor:
        cursor.execute(
            "SELECT id FROM festival_campaigns WHERE id=%s AND status='draft'",
            (campaign_id,),
        )
        return cursor.fetchone() is not None


def _festival_upload_url(file_storage, media_kind):
    """Validate festival media and upload it to Cloudinary only."""
    if not file_storage or not file_storage.filename:
        raise ValueError("Please choose a file.")

    from app import CLOUDINARY_ENABLED
    if not CLOUDINARY_ENABLED:
        raise ValueError(
            "Cloudinary is not configured. Festival upload is safely disabled."
        )

    filename = file_storage.filename
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    limits = {
        "gif": {"gif": 20 * 1024 * 1024},
        "video": {"mp4": 50 * 1024 * 1024},
        "banner": {
            "jpg": 10 * 1024 * 1024,
            "jpeg": 10 * 1024 * 1024,
            "png": 10 * 1024 * 1024,
            "webp": 10 * 1024 * 1024,
        },
        "logo": {
            "jpg": 10 * 1024 * 1024,
            "jpeg": 10 * 1024 * 1024,
            "png": 10 * 1024 * 1024,
            "webp": 10 * 1024 * 1024,
        },
    }
    if media_kind not in limits or extension not in limits[media_kind]:
        raise ValueError("Invalid file type for this festival media field.")

    stream = file_storage.stream
    original_position = stream.tell()
    stream.seek(0, 2)
    file_size = stream.tell()
    stream.seek(original_position)

    if file_size <= 0 or file_size > limits[media_kind][extension]:
        raise ValueError("File is empty or exceeds the allowed size limit.")

    header = stream.read(12)
    stream.seek(original_position)

    if media_kind == "gif":
        valid_header = header.startswith((b"GIF87a", b"GIF89a"))
    elif media_kind == "video":
        valid_header = len(header) >= 12 and header[4:8] == b"ftyp"
    else:
        valid_header = (
            header.startswith(b"\xff\xd8\xff")
            or header.startswith(b"\x89PNG\r\n\x1a\n")
            or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
        )

    if not valid_header:
        raise ValueError("The file content does not match its extension.")

    from app import cloudinary
    upload_options = {
        "folder": "kiyara/festival",
        "resource_type": "video" if media_kind == "video" else "image",
        "use_filename": False,
        "unique_filename": True,
        "overwrite": False,
    }
    if media_kind == "video":
        upload_options["eager_async"] = False

    result = cloudinary.uploader.upload(file_storage, **upload_options)
    secure_url = result.get("secure_url")

    if not secure_url or not secure_url.startswith("https://"):
        raise ValueError("Cloudinary did not return a secure media URL.")

    return secure_url


@festival_theme_bp.post("/<int:campaign_id>/media/<media_kind>")
def upload_festival_media(campaign_id, media_kind):
    if media_kind not in ("gif", "video", "banner", "logo"):
        abort(404)

    db = _database()
    try:
        if not _festival_campaign_is_draft(campaign_id):
            flash("Only Draft campaigns can be edited. Active campaigns are protected.", "warning")
            return redirect(url_for("festival_theme.admin_festival_themes"))

        field_names = {
            "gif": "gif_file",
            "video": "video_file",
            "banner": "banner_file",
            "logo": "logo_file",
        }
        columns = {
            "gif": "gif_url",
            "video": "video_url",
            "banner": "banner_url",
            "logo": "festival_logo_url",
        }

        field_name = field_names[media_kind]
        media_url = _festival_upload_url(
            request.files.get(field_name), media_kind
        )
        column = columns[media_kind]

        with db.cursor() as cursor:
            cursor.execute(
                f"""
                INSERT INTO festival_campaign_media (campaign_id, {column})
                VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE {column}=VALUES({column})
                """,
                (campaign_id, media_url),
            )
        db.commit()
        flash(f"Festival {media_kind.upper()} uploaded and saved to Draft.", "success")
    except ValueError as exc:
        db.rollback()
        flash(str(exc), "danger")
    except Exception:
        db.rollback()
        current_app.logger.exception("Festival media upload failed.")
        flash("Festival media upload failed. Existing campaign data was not intentionally changed.", "danger")

    return redirect(url_for("festival_theme.admin_festival_themes"))


@festival_theme_bp.post("/<int:campaign_id>/message")
def save_festival_message(campaign_id):
    message = (request.form.get("festival_message") or "").strip()

    if len(message) > 5000:
        flash("Festival message must be 5000 characters or fewer.", "danger")
        return redirect(url_for("festival_theme.admin_festival_themes"))

    db = _database()
    try:
        if not _festival_campaign_is_draft(campaign_id):
            flash("Only Draft campaigns can be edited. Active campaigns are protected.", "warning")
            return redirect(url_for("festival_theme.admin_festival_themes"))

        with db.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO festival_campaign_media (campaign_id, festival_message)
                VALUES (%s, %s)
                ON DUPLICATE KEY UPDATE festival_message=VALUES(festival_message)
                """,
                (campaign_id, message or None),
            )
        db.commit()
        flash("Festival message saved to Draft.", "success")
    except Exception:
        db.rollback()
        current_app.logger.exception("Festival message save failed.")
        flash("Festival message could not be saved.", "danger")

    return redirect(url_for("festival_theme.admin_festival_themes"))
