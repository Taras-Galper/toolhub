"""Example ToolHub CLI tool: rectangular plate with a hole grid -> DXF R12 (no dependencies)."""
import argparse
import math
import os
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--width", type=float, required=True)
p.add_argument("--height", type=float, required=True)
p.add_argument("--radius", type=float, default=0)
p.add_argument("--hole_d", type=float, default=8.5)
p.add_argument("--margin", type=float, default=15)
p.add_argument("--cols", type=int, default=2)
p.add_argument("--rows", type=int, default=2)
p.add_argument("--name", default="plate")
a = p.parse_args()

out = Path(os.environ.get("TOOLHUB_OUT", "out"))
out.mkdir(parents=True, exist_ok=True)

r = max(0.0, min(a.radius, a.width / 2, a.height / 2))
ents: list[str] = []


def line(x1, y1, x2, y2):
    ents.append(f"0\nLINE\n8\nCUT\n10\n{x1:.4f}\n20\n{y1:.4f}\n30\n0\n11\n{x2:.4f}\n21\n{y2:.4f}\n31\n0\n")


def arc(cx, cy, rad, a1, a2):
    ents.append(f"0\nARC\n8\nCUT\n10\n{cx:.4f}\n20\n{cy:.4f}\n30\n0\n40\n{rad:.4f}\n50\n{a1:.4f}\n51\n{a2:.4f}\n")


def circle(cx, cy, rad):
    ents.append(f"0\nCIRCLE\n8\nHOLES\n10\n{cx:.4f}\n20\n{cy:.4f}\n30\n0\n40\n{rad:.4f}\n")


W, H = a.width, a.height
line(r, 0, W - r, 0)
line(W, r, W, H - r)
line(W - r, H, r, H)
line(0, H - r, 0, r)
if r > 0:
    arc(W - r, r, r, 270, 360)
    arc(W - r, H - r, r, 0, 90)
    arc(r, H - r, r, 90, 180)
    arc(r, r, r, 180, 270)

holes = 0
if a.hole_d > 0 and a.cols > 0 and a.rows > 0:
    xs = [W / 2] if a.cols == 1 else [a.margin + i * (W - 2 * a.margin) / (a.cols - 1) for i in range(a.cols)]
    ys = [H / 2] if a.rows == 1 else [a.margin + j * (H - 2 * a.margin) / (a.rows - 1) for j in range(a.rows)]
    for x in xs:
        for y in ys:
            circle(x, y, a.hole_d / 2)
            holes += 1

dxf = "0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n0\nSECTION\n2\nENTITIES\n" + "".join(ents) + "0\nENDSEC\n0\nEOF\n"
fname = out / f"{a.name}_{W:g}x{H:g}.dxf"
fname.write_text(dxf, encoding="ascii")
perimeter = 2 * (W + H) - 8 * r + 2 * math.pi * r
print(f"Plate {W:g} x {H:g} mm, corner R{r:g}, {holes} holes of D{a.hole_d:g}")
print(f"Cut length approx. {perimeter + holes * math.pi * a.hole_d:.0f} mm")
print(f"Saved {fname.name}")
