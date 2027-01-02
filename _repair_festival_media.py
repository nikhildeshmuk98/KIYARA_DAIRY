from pathlib import Path
import re

admin_path = Path("templates/admin/festivetheme.html")
festival_path = Path("templates/partials/festival_hero.html")
backend_path = Path("festival_theme.py")

admin = admin_path.read_text(encoding="utf-8")

# 1. Repair the title block: JavaScript must not be inside the title.
pattern = r"\{% block title %\}.*?\{% endblock %\}"
replacement = "{% block title %}Festival Theme Management | KIYARA Dairy{% endblock %}"

admin, count = re.subn(pattern, replacement, admin, count=1, flags=re.S)
if count != 1:
    raise SystemExit("STOP: Could not safely identify admin title block.")

# 2. Put media preview JavaScript inside the content block.
if "previewFile(gifInput" not in admin:
    preview_js = r"""
<script>
(function () {
    document.querySelectorAll('.festival-media-card').forEach(function (card) {
        const gifInput = card.querySelector('input[name="gif_file"]');
        const bannerInput = card.querySelector('input[name="banner_file"]');

        function previewFile(input, selector) {
            if (!input) return;
            input.addEventListener('change', function () {
                const preview = card.querySelector(selector);
                const file = input.files && input.files[0];
                if (!preview || !file) return;
                if (preview.dataset.objectUrl) {
                    URL.revokeObjectURL(preview.dataset.objectUrl);
                }
                preview.dataset.objectUrl = URL.createObjectURL(file);
                preview.src = preview.dataset.objectUrl;
                preview.hidden = false;
            });
        }

        previewFile(gifInput, '.js-gif-preview');
        previewFile(bannerInput, '.js-banner-preview');

        const previewButton = card.querySelector('.js-preview-message');
        const message = card.querySelector('textarea[name="festival_message"]');
        const previewBox = card.querySelector('.js-message-preview');
        const previewText = card.querySelector('.js-message-preview-text');

        if (previewButton && message && previewBox && previewText) {
            previewButton.addEventListener('click', function () {
                previewText.textContent =
                    message.value || 'Your festival message preview will appear here.';
                previewBox.hidden = false;
            });
        }
    });
})();
</script>
"""
    marker = "{% endblock %}"
    pos = admin.rfind(marker)
    if pos < 0:
        raise SystemExit("STOP: Content block ending not found.")
    admin = admin[:pos] + preview_js + "\n" + admin[pos:]

admin_path.write_text(admin, encoding="utf-8", newline="\n")
print("PASS: Admin title and preview script repaired.")

# 3. Restore festival decorations using Unicode code points.
festival = festival_path.read_text(encoding="utf-8")

decoration = """{% set fh_decoration = {
    'new_year': '\\U00002728 \\U0001F386 \\U00002728',
    'sankranti': '\\U00002600\\uFE0F \\U0001FA81 \\U00002600\\uFE0F',
    'ugadi': '\\U0001F33F \\U0001F338 \\U0001F33F',
    'holi': '\\U0001F3A8 \\U0001F308 \\U0001F3A8',
    'eid': '\\U0001F319 \\U00002728 \\U0001F319',
    'diwali': '\\U0001FA94 \\U00002728 \\U0001FA94',
    'dussehra': '\\U0001F3F5\\uFE0F \\U0001F3F9 \\U0001F3F5\\uFE0F',
    'christmas': '\\U0001F384 \\U00002B50 \\U0001F384'
} %}"""

festival, count = re.subn(
    r"\{% set fh_decoration = \{.*?\} %\}",
    lambda match: decoration,
    festival,
    count=1,
    flags=re.S,
)
if count != 1:
    raise SystemExit("STOP: Festival decoration block not found.")

festival = festival.replace(
    "fh_decoration.get(fh_key, '? ?? ?')",
    "fh_decoration.get(fh_key, '\\U00002728 \\U0001F338 \\U00002728')",
)
festival_path.write_text(festival, encoding="utf-8", newline="\n")
print("PASS: Festival decorations restored.")

# 4. Qualify joined-table sorting.
backend = backend_path.read_text(encoding="utf-8")
old_order = "ORDER BY created_at DESC, id DESC"
new_order = "ORDER BY c.created_at DESC, c.id DESC"

if old_order not in backend:
    raise SystemExit("STOP: Expected campaign ORDER BY clause not found.")

backend = backend.replace(old_order, new_order, 1)
backend_path.write_text(backend, encoding="utf-8", newline="\n")
print("PASS: Campaign SQL ordering qualified.")
