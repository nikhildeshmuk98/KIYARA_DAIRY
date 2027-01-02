from pathlib import Path

p = Path("festival_theme.py")
s = p.read_text(encoding="utf-8")

old_active = """                    SELECT id, festival_key, festival_name, theme_key,
                           start_date, end_date, priority
                    FROM festival_campaigns
                    WHERE status = 'active'
"""
new_active = """                    SELECT c.id, c.festival_key, c.festival_name, c.theme_key,
                           c.start_date, c.end_date, c.priority,
                           m.gif_url, m.banner_url, m.festival_message
                    FROM festival_campaigns c
                    LEFT JOIN festival_campaign_media m
                      ON m.campaign_id = c.id
                    WHERE c.status = 'active'
"""
if old_active not in s:
    raise SystemExit("STOP: Active campaign SQL anchor not found.")

s = s.replace(old_active, new_active, 1)

old_admin = """                SELECT id, festival_key, festival_name, theme_key,
                       start_date, end_date, status, priority
                FROM festival_campaigns
"""
new_admin = """                SELECT c.id, c.festival_key, c.festival_name, c.theme_key,
                       c.start_date, c.end_date, c.status, c.priority,
                       m.gif_url, m.banner_url, m.festival_message
                FROM festival_campaigns c
                LEFT JOIN festival_campaign_media m
                  ON m.campaign_id = c.id
"""
if old_admin not in s:
    raise SystemExit("STOP: Admin campaign SQL anchor not found.")

s = s.replace(old_admin, new_admin, 1)

if "def upload_festival_media(" in s:
    raise SystemExit("STOP: Festival media routes already exist. No changes made.")

addition = r'''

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
    """Upload festival media to Cloudinary only; never use Render local disk."""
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
        "banner": {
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

    valid_header = (
        header.startswith((b"GIF87a", b"GIF89a"))
        if media_kind == "gif"
        else (
            header.startswith(b"\xff\xd8\xff")
            or header.startswith(b"\x89PNG\r\n\x1a\n")
            or (header.startswith(b"RIFF") and header[8:12] == b"WEBP")
        )
    )
    if not valid_header:
        raise ValueError("The file content does not match its image extension.")

    from app import cloudinary
    result = cloudinary.uploader.upload(
        file_storage,
        folder="kiyara/festival",
        resource_type="image",
        use_filename=False,
        unique_filename=True,
        overwrite=False,
    )
    secure_url = result.get("secure_url")
    if not secure_url or not secure_url.startswith("https://"):
        raise ValueError("Cloudinary did not return a secure media URL.")

    return secure_url


@festival_theme_bp.post("/<int:campaign_id>/media/<media_kind>")
def upload_festival_media(campaign_id, media_kind):
    if media_kind not in ("gif", "banner"):
        abort(404)

    db = _database()
    try:
        if not _festival_campaign_is_draft(campaign_id):
            flash("Only Draft campaigns can be edited. Active campaigns are protected.", "warning")
            return redirect(url_for("festival_theme.admin_festival_themes"))

        field_name = "gif_file" if media_kind == "gif" else "banner_file"
        media_url = _festival_upload_url(request.files.get(field_name), media_kind)
        column = "gif_url" if media_kind == "gif" else "banner_url"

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
'''

p.write_text(s + addition, encoding="utf-8")
print("FESTIVAL MEDIA BACKEND ROUTES ADDED")
