"""Draw packaging/edgesentinel.ico (run again only to change the icon)."""

from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((32, 32, S - 32, S - 32), 220, fill="#0f172a", outline="#1e3a5f", width=20)
# Corner marks of a detection box around a lens
L, R, T = 210, S - 210, 48
for x, dx in ((L, 1), (R, -1)):
    for y, dy in ((L, 1), (R, -1)):
        d.line((x, y, x + dx * 170, y), fill="#4ade80", width=T)
        d.line((x, y, x, y + dy * 170), fill="#4ade80", width=T)
        d.ellipse((x - T / 2, y - T / 2, x + T / 2, y + T / 2), fill="#4ade80")
c = S / 2
for r, color in ((190, "#38bdf8"), (130, "#0f172a"), (75, "#e2e8f0")):
    d.ellipse((c - r, c - r, c + r, c + r), fill=color)
img.save(Path(__file__).with_name("edgesentinel.ico"), sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
