"""Generate original GPU Guard shield icons (requires Pillow; only for development)."""
from pathlib import Path
from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
OUT = HERE / "assets"
COLORS = {"green": "#10B981", "amber": "#F59E0B", "red": "#EF4444", "slate": "#64748B"}

def icon(color: str) -> Image.Image:
    scale = 4
    size = 64 * scale
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    s = lambda v: int(v * scale)
    # Soft dark rim keeps the badge visible on both light and dark taskbars.
    d.ellipse((s(2), s(2), s(62), s(62)), fill="#0B1220")
    d.ellipse((s(5), s(5), s(59), s(59)), fill=color)
    # Subtle top highlight.
    d.arc((s(8), s(8), s(56), s(56)), 205, 325, fill="#FFFFFF", width=s(2))
    # Shield silhouette.
    shield = [(s(32), s(12)), (s(49), s(18)), (s(48), s(32)), (s(45), s(41)), (s(40), s(47)), (s(32), s(52)), (s(24), s(47)), (s(19), s(41)), (s(16), s(32)), (s(15), s(18))]
    d.polygon(shield, fill="#FFFFFF")
    # A small chip inside the shield: three memory bars.
    ink = "#0B1220"
    d.rounded_rectangle((s(22), s(23), s(42), s(40)), radius=s(3), fill=ink)
    d.rectangle((s(26), s(27), s(38), s(30)), fill="#FFFFFF")
    d.rectangle((s(26), s(33), s(33), s(36)), fill="#FFFFFF")
    d.ellipse((s(35), s(33), s(38), s(36)), fill="#FFFFFF")
    return im.resize((64, 64), Image.Resampling.LANCZOS)

if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, color in COLORS.items():
        big = icon(color)
        big.save(OUT / f"tray-{name}.ico", format="ICO", sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
        big.resize((128, 128), Image.Resampling.LANCZOS).save(OUT / f"tray-{name}.png")
    print("icons:", ", ".join(sorted(p.name for p in OUT.iterdir())))
