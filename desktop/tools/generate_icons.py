"""Export the checked-in SVG mark. Dev dependencies: Pillow, resvg-py."""
from io import BytesIO
from pathlib import Path

from PIL import Image
from resvg_py import svg_to_bytes

assets = Path(__file__).resolve().parents[1] / "assets"
mark = (assets / "fallguard-mark.svg").read_text(encoding="utf-8")
logo = mark.replace('width="128" height="128"', 'width="512" height="512"', 1)
logo = logo.replace('  <g fill=', '  <rect width="128" height="128" rx="24" fill="#090909"/>\n  <g fill=', 1)
(assets / "fallguard-logo.svg").write_text(logo, encoding="utf-8")
for filename, source, size in [
    ("fallguard-mark.png", mark, 128),
    ("fallguard-logo.png", logo, 512),
    ("icon-192.png", logo, 192),
    ("apple-touch-icon.png", logo, 180),
]:
    (assets / filename).write_bytes(svg_to_bytes(svg_string=source, width=size, height=size, skip_system_fonts=True))

image = Image.open(BytesIO(svg_to_bytes(svg_string=logo, width=1024, height=1024, skip_system_fonts=True)))
sizes = [(size, size) for size in (16, 20, 24, 32, 40, 48, 64, 128, 256)]
image.save(assets / "fallguard.ico", format="ICO", sizes=sizes)
print("Exported SVG, transparent mark, PNGs and nine Windows ICO resolutions.")
