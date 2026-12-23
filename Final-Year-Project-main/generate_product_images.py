import hashlib
import os
import re
from PIL import Image, ImageDraw, ImageFont

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CATALOG_IMG_DIR = os.path.join(BASE_DIR, "static", "products", "catalog")

CATEGORY_PALETTES = {
    "Fruit": [(225, 29, 72), (251, 146, 60), (255, 241, 242)],
    "Vegetable": [(21, 128, 61), (74, 222, 128), (240, 253, 244)],
    "Dairy Product": [(3, 105, 161), (56, 189, 248), (240, 249, 255)],
    "Pulses": [(180, 83, 9), (251, 191, 36), (255, 251, 235)],
    "Cereals": [(161, 98, 7), (234, 179, 8), (254, 252, 232)],
    "Grains": [(101, 163, 13), (163, 230, 53), (247, 254, 231)],
    "Spice & Herbs": [(153, 27, 27), (248, 113, 113), (254, 242, 242)],
}


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    digest = hashlib.md5(name.encode("utf-8")).hexdigest()[:6]
    return f"{slug[:40]}-{digest}"


def _load_font(size: int, bold: bool = False):
    candidates = [
        "C:/Windows/Fonts/segoeuib.ttf" if bold else "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def ensure_unique_product_image(name: str, category: str, state: str = "India", price: float = 0.0) -> str:
    """
    Generates a unique PNG image in static/products/catalog/ for a product and returns its /static/... URL.
    """
    os.makedirs(CATALOG_IMG_DIR, exist_ok=True)
    fname = f"{_slugify(name)}.png"
    out_path = os.path.join(CATALOG_IMG_DIR, fname)
    rel_url = f"/static/products/catalog/{fname}"
    if os.path.exists(out_path):
        return rel_url

    w, h = 600, 400
    primary, accent, soft_bg = CATEGORY_PALETTES.get(category, [(27, 138, 62), (64, 191, 106), (240, 253, 244)])
    h_bytes = hashlib.sha256(name.encode("utf-8")).digest()

    # Slight unique tint shift per product so every card looks distinct
    r_shift = (h_bytes[0] % 35) - 17
    g_shift = (h_bytes[1] % 35) - 17
    b_shift = (h_bytes[2] % 35) - 17
    c1 = (max(10, min(230, primary[0] + r_shift)), max(10, min(230, primary[1] + g_shift)), max(10, min(230, primary[2] + b_shift)))
    c2 = (max(20, min(245, accent[0] - r_shift)), max(20, min(245, accent[1] - g_shift)), max(20, min(245, accent[2] - b_shift)))

    img = Image.new("RGB", (w, h), soft_bg)
    draw = ImageDraw.Draw(img)

    # Diagonal gradient header band
    for y in range(250):
        t = y / 250.0
        col = (
            int(c1[0] * (1 - t) + c2[0] * t),
            int(c1[1] * (1 - t) + c2[1] * t),
            int(c1[2] * (1 - t) + c2[2] * t),
        )
        draw.line([(0, y), (w, y)], fill=col)

    # Unique geometric botanical shapes seeded from hash
    cx = 430 + (h_bytes[3] % 70) - 35
    cy = 125 + (h_bytes[4] % 40) - 20
    radius = 64 + (h_bytes[5] % 24)
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=soft_bg)
    inner_r = int(radius * 0.68)
    draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], fill=c1)

    # Secondary accent motifs depending on category
    for i in range(3):
        ox = 350 + ((h_bytes[6 + i] * 31) % 210)
        oy = 40 + ((h_bytes[9 + i] * 29) % 175)
        orad = 14 + (h_bytes[12 + i] % 18)
        draw.ellipse([ox - orad, oy - orad, ox + orad, oy + orad], outline=soft_bg, width=3)

    # Bottom white info card
    draw.rectangle([0, 240, w, h], fill=(255, 255, 255))
    draw.rectangle([0, 236, w, 244], fill=c1)

    font_badge = _load_font(18, bold=True)
    font_title = _load_font(30, bold=True)
    font_sub = _load_font(20, bold=False)

    # Category pill
    draw.rounded_rectangle([28, 26, 28 + max(150, len(category) * 14 + 36), 62], radius=16, fill=(255, 255, 255))
    draw.text((44, 34), category.upper(), fill=c1, font=font_badge)

    # Monogram badge inside central circle
    initials = "".join([p[0] for p in name.replace("Farm Fresh ", "").split()[:2]]).upper() or "FM"
    font_mono = _load_font(38, bold=True)
    draw.text((cx - 26, cy - 22), initials, fill=(255, 255, 255), font=font_mono)

    # Title & origin text
    clean_title = name if len(name) <= 30 else name[:27] + "..."
    draw.text((28, 264), clean_title, fill=(23, 28, 25), font=font_title)
    draw.text((28, 314), f"Origin: {state or 'India'}  |  Farmers Market Place", fill=(100, 116, 139), font=font_sub)
    if price > 0:
        draw.text((28, 350), f"Market Rate: Rs {price:.2f} / unit", fill=c1, font=font_badge)

    img.save(out_path, format="PNG", optimize=True)
    return rel_url
