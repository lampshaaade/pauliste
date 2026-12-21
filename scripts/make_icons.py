"""Generate the app icons (vinyl record on a dark background).

uv run --with pillow python scripts/make_icons.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "pauliste" / "static"
BG = (20, 16, 31)
PINK = (255, 79, 154)
VIOLET = (124, 92, 255)


def icon(size: int) -> Image.Image:
    s = size * 4  # supersample
    img = Image.new("RGB", (s, s), BG)
    d = ImageDraw.Draw(img)
    c = s / 2
    r = s * 0.34  # inside the maskable safe zone (40% radius)
    d.ellipse((c - r, c - r, c + r, c + r), fill=(10, 8, 16))
    for i, k in enumerate((0.92, 0.80, 0.68, 0.56)):
        rr = r * k
        d.ellipse((c - rr, c - rr, c + rr, c + rr), outline=(45, 40, 66), width=max(2, s // 160))
    lr = r * 0.40
    d.pieslice((c - lr, c - lr, c + lr, c + lr), 90, 270, fill=PINK)
    d.pieslice((c - lr, c - lr, c + lr, c + lr), 270, 90, fill=VIOLET)
    hr = r * 0.07
    d.ellipse((c - hr, c - hr, c + hr, c + hr), fill=BG)
    return img.resize((size, size), Image.LANCZOS)


for size, name in ((192, "icon-192.png"), (512, "icon-512.png"), (180, "apple-touch-icon.png")):
    icon(size).save(OUT / name)
    print("wrote", name)
