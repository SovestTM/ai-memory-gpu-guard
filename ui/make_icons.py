"""Generate original GPU Guard icons (development helper; requires Pillow).

Design: dark rounded app tile with a softly glowing shield and a memory-chip
glyph. The same shield geometry is used for every tray state, only its palette
changes. Runtime uses only the committed .ico/.png assets, not this script.
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parent
OUT = HERE / "assets"
S = 1024
ICO_SIZES = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)]

STATES = {
    "green": dict(border=(48, 78, 112), glow=(16, 185, 129), rim=((209, 250, 229), (45, 212, 191)),
                  shield=((52, 211, 153), (5, 150, 145)), bars=(236, 254, 255)),
    "amber": dict(border=(94, 72, 42), glow=(245, 158, 11), rim=((255, 243, 199), (253, 186, 116)),
                  shield=((253, 224, 120), (217, 119, 6)), bars=(255, 250, 224)),
    "red": dict(border=(104, 48, 58), glow=(239, 68, 68), rim=((254, 226, 226), (252, 165, 165)),
                shield=((248, 113, 113), (185, 28, 28)), bars=(255, 235, 235)),
    "slate": dict(border=(72, 88, 110), glow=(100, 116, 139), rim=((226, 232, 240), (148, 163, 184)),
                  shield=((203, 213, 225), (100, 116, 139)), bars=(241, 245, 249)),
}


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(len(a)))


def gradient(size, top, bottom):
    w, h = size
    im = Image.new("RGBA", size)
    px = im.load()
    for y in range(h):
        color = lerp(top, bottom, y / max(1, h - 1))
        for x in range(w):
            px[x, y] = color
    return im


def mask_gradient(size, top, bottom, mask):
    image = gradient(size, top, bottom)
    image.putalpha(mask)
    return image


def bez(p0, p1, p2, p3, n=32):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        pts.append((u*u*u*p0[0] + 3*u*u*t*p1[0] + 3*u*t*t*p2[0] + t*t*t*p3[0],
                    u*u*u*p0[1] + 3*u*u*t*p1[1] + 3*u*t*t*p2[1] + t*t*t*p3[1]))
    return pts


def shield_mask(size, box):
    """Elegant curved shield silhouette, drawn antialiased at high resolution."""
    x, y, w, h = box
    def P(px, py):
        return (x + px * w, y + py * h)
    pts = bez(P(.50, .02), P(.64, .13), P(.77, .17), P(.94, .18))
    pts += [P(.94, .49)]
    pts += bez(P(.94, .49), P(.93, .72), P(.75, .88), P(.50, .99))
    pts += bez(P(.50, .99), P(.25, .88), P(.07, .72), P(.06, .49))
    pts += [P(.06, .18)]
    pts += bez(P(.06, .18), P(.23, .17), P(.36, .13), P(.50, .02))
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    return mask


def chip(draw, cx, cy, w, h, ink, bars):
    r = int(min(w, h) * .16)
    x0, y0 = cx - w // 2, cy - h // 2
    draw.rounded_rectangle((x0, y0, x0 + w, y0 + h), radius=r, fill=ink)
    pad = int(w * .16)
    bh = int(h * .15)
    gap = int(h * .12)
    draw.rounded_rectangle((x0 + pad, y0 + pad, x0 + w - pad, y0 + pad + bh), radius=bh // 2, fill=bars)
    y2 = y0 + pad + bh + gap
    short = x0 + int(w * .54)
    draw.rounded_rectangle((x0 + pad, y2, short, y2 + bh), radius=bh // 2, fill=bars)
    rr = int(h * .095)
    dx = x0 + w - pad - rr
    dy = y2 + bh // 2
    draw.ellipse((dx - rr, dy - rr, dx + rr, dy + rr), fill=bars)


def icon(state: str) -> Image.Image:
    c = STATES[state]
    im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    box = (48, 48, S - 48, S - 48)
    tile = Image.new("L", (S, S), 0)
    ImageDraw.Draw(tile).rounded_rectangle(box, radius=230, fill=255)
    im.alpha_composite(mask_gradient((S, S), (24, 41, 66, 255), (5, 12, 24, 255), tile))
    draw = ImageDraw.Draw(im)
    draw.rounded_rectangle(box, radius=230, outline=(*c["border"], 255), width=14)
    # Soft aura behind the shield.
    silhouette = shield_mask(S, (218, 150, 588, 680))
    glow = Image.new("RGBA", (S, S), (*c["glow"], 0))
    glow.putalpha(silhouette.point(lambda v: int(v * .55)))
    glow = glow.filter(ImageFilter.GaussianBlur(52))
    im.alpha_composite(glow)
    rim = shield_mask(S, (210, 142, 604, 696))
    im.alpha_composite(mask_gradient((S, S), (*c["rim"][0], 255), (*c["rim"][1], 255), rim))
    im.alpha_composite(mask_gradient((S, S), (*c["shield"][0], 255), (*c["shield"][1], 255), silhouette))
    # Deliberately no vertical glass stripe: it added visual noise and was the
    # detail removed after the owner's review of concept B.
    draw = ImageDraw.Draw(im)
    chip(draw, S // 2, 500, 250, 176, (6, 20, 33, 255), (*c["bars"], 255))
    return im.resize((512, 512), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for state in STATES:
        big = icon(state)
        big.save(OUT / f"tray-{state}.ico", format="ICO", sizes=ICO_SIZES)
        big.save(OUT / f"tray-{state}.png")
    green = icon("green")
    green.save(OUT / "app.ico", format="ICO", sizes=ICO_SIZES)
    green.save(OUT / "app.png")
    green.resize((42, 42), Image.Resampling.LANCZOS).save(OUT / "app-42.png")
    print("icons:", ", ".join(sorted(p.name for p in OUT.iterdir())))
