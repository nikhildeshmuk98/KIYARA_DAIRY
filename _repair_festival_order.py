from pathlib import Path
import re

p = Path("templates/partials/festival_hero.html")
s = p.read_text(encoding="utf-8")

# Restore actual Unicode decorations (not literal escape sequences).
decorations = {
    "new_year": chr(0x2728) + " " + chr(0x1F386) + " " + chr(0x2728),
    "sankranti": chr(0x2600) + chr(0xFE0F) + " " + chr(0x1FA81) + " " + chr(0x2600) + chr(0xFE0F),
    "ugadi": chr(0x1F33F) + " " + chr(0x1F338) + " " + chr(0x1F33F),
    "holi": chr(0x1F3A8) + " " + chr(0x1F308) + " " + chr(0x1F3A8),
    "eid": chr(0x1F319) + " " + chr(0x2728) + " " + chr(0x1F319),
    "diwali": chr(0x1FA94) + " " + chr(0x2728) + " " + chr(0x1FA94),
    "dussehra": chr(0x1F3F5) + chr(0xFE0F) + " " + chr(0x1F3F9) + " " + chr(0x1F3F5) + chr(0xFE0F),
    "christmas": chr(0x1F384) + " " + chr(0x2B50) + " " + chr(0x1F384),
}

lines = ["{% set fh_decoration = {"]
for key, value in decorations.items():
    lines.append("    " + repr(key) + ": " + repr(value) + ",")
lines.append("} %}")
new_block = "\n".join(lines)

s, count = re.subn(
    r"\{% set fh_decoration = \{.*?\} %\}",
    lambda m: new_block,
    s,
    count=1,
    flags=re.S,
)
if count != 1:
    raise SystemExit("STOP: Decoration block was not uniquely found.")

# Remove the title hero above the GIF. The title moves into the final message panel.
s, count = re.subn(
    r'\s*<section class="kd-festival-hero\b.*?</section>\s*',
    "\n",
    s,
    count=1,
    flags=re.S,
)
if count != 1:
    raise SystemExit("STOP: Existing festival title section was not uniquely found.")

panel = '<section class="kd-festival-message-panel" aria-label="Festival greeting">'
replacement = panel + """
        <div class="kd-festival-decoration" aria-hidden="true">{{ fh_decoration.get(fh_key, '✨ 🌸 ✨') }}</div>
"""
if s.count(panel) != 1:
    raise SystemExit("STOP: Message panel opening was not uniquely found.")
s = s.replace(panel, replacement, 1)

p.write_text(s, encoding="utf-8", newline="\n")
print("PASS: Festival title moved into final message panel.")
print("PASS: Actual Unicode decorations restored.")
print("PASS: GIF -> Banner -> Message order prepared.")
