"""Generate the Swad Ghar restaurant logo (emerald + gold badge)."""
import math
import os

from PIL import Image, ImageDraw, ImageFont

W = H = 1024
EMERALD = (6, 95, 70)        # #065f46
EMERALD_D = (4, 74, 56)      # darker edge
GOLD = (245, 158, 11)        # #f59e0b
GOLD_D = (217, 119, 6)       # #d97706
CREAM = (255, 248, 236)      # #fff8ec
WHITE = (255, 255, 255)

FONT_DIR = r"C:\Windows\Fonts"
LATIN = os.path.join(FONT_DIR, "georgiaz.ttf")      # Georgia Bold (caps)
LATIN_B = os.path.join(FONT_DIR, "segoeuib.ttf")    # Segoe UI Bold
BN = os.path.join(FONT_DIR, "kalpurush.ttf")        # Bengali
BN_B = os.path.join(FONT_DIR, "kalpurush ANSI.ttf")


def font(path, size):
    return ImageFont.truetype(path, size)


def text_spaced(draw, xy, text, fnt, fill, spacing=6, anchor="mm"):
    """Draw text with manual letter-spacing; returns total width."""
    widths = [draw.textlength(ch, font=fnt) for ch in text]
    total = sum(widths) + spacing * (len(text) - 1)
    x, y = xy
    if anchor[0] == "m":
        x -= total / 2
    elif anchor[0] == "r":
        x -= total
    for ch, w in zip(text, widths):
        draw.text((x, y), ch, font=fnt, fill=fill, anchor="l" + anchor[1])
        x += w + spacing
    return total


def star(draw, cx, cy, r, fill):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    draw.polygon(pts, fill=fill)


img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# --- badge circles ---
d.ellipse((10, 10, W - 10, H - 10), fill=GOLD)                 # outer gold ring
d.ellipse((34, 34, W - 34, H - 34), fill=EMERALD_D)             # dark edge
d.ellipse((48, 48, W - 48, H - 48), fill=EMERALD)               # main emerald
# thin gold inner rings
d.ellipse((120, 120, W - 120, H - 120), outline=GOLD, width=5)
d.ellipse((140, 140, W - 140, H - 140), outline=GOLD, width=2)

# --- top text ---
f_top = font(LATIN, 96)
text_spaced(d, (W / 2, 255), "SWAD GHAR", f_top, WHITE, spacing=10)

# tiny tagline under top text
f_tag = font(LATIN_B, 34)
text_spaced(d, (W / 2, 330), "AUTHENTIC KITCHEN", f_tag, GOLD, spacing=6)

# --- center icon: dining cloche (food dome) ---
cx, cy = W // 2, 585
# knob
d.ellipse((cx - 16, cy - 195, cx + 16, cy - 163), fill=GOLD)
# dome
d.pieslice((cx - 175, cy - 175, cx + 175, cy + 55), start=180, end=360,
           fill=CREAM, outline=GOLD_D, width=8)
# base bar under dome (touching the dome edge)
d.rounded_rectangle((cx - 215, cy + 45, cx + 215, cy + 85), radius=18,
                    fill=CREAM, outline=GOLD_D, width=7)
# plate (overlaps the base bar so no gap)
d.ellipse((cx - 250, cy + 75, cx + 250, cy + 140), fill=CREAM,
          outline=GOLD_D, width=7)

# --- Bengali name ---
f_bn = font(BN, 116)
d.text((cx, 800), "\u09b8\u09cd\u09ac\u09be\u09a6\u0998\u09b0", font=f_bn,
       fill=GOLD, anchor="mm")

# divider dots + est text
for i, x in enumerate(range(cx - 150, cx + 151, 30)):
    r = 6 if i % 2 == 0 else 4
    d.ellipse((x - r, 875 - r, x + r, 875 + r), fill=GOLD)
f_est = font(LATIN_B, 32)
text_spaced(d, (cx, 930), "EST. 2026  \u00b7  DHAKA", f_est, WHITE, spacing=4)

out = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "rms", "static", "rms", "logo.png")
img.save(out)
print("saved", out, img.size)
