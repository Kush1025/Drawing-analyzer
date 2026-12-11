"""Generate the sample test pack (Rev A and Rev B) plus its ground truth.

Why this exists
---------------
The extractors we build later need drawings whose correct answer we already know. This script draws them and
writes that answer to ``expected.json``. Both come from the same ``SPEC`` dicts below, so the drawings and the
ground truth always agree.

What it makes (all in this ``samples/`` folder)
-----------------------------------------------
1. ``bracket_revA.pdf`` / ``bracket_revB.pdf``: a 2-sheet A3 landscape vector drawing made with reportlab.
   Sheet 1 has a front view, dimensions (one rotated 90 degrees), tolerances, a GD&T frame drawn as separate boxed
   cells, notes, a ruled BOM table and a ruled title block. Sheet 2 has a detail view and the same title block.
2. ``bracket_revA_scan.png`` / ``bracket_revB_scan.png``: sheet 1 rendered at 200 DPI with PyMuPDF, then made to
   look scanned with OpenCV (blur, noise, specks). A fixed random seed makes each run produce the same files.
3. ``floorplan_revA.svg`` / ``floorplan_revB.svg``: a floor plan written as plain SVG text: walls, door arcs,
   windows, room names, a door/window schedule and a ``LABEL: VALUE`` title block.
4. ``block_revA.stl`` / ``block_revB.stl``: 3D meshes made with trimesh: a box, then a taller box with a boss.
5. ``expected.json``: title-block values, BOM rows, key callouts and the differences between the revisions.

How to run:  backend\\.venv\\Scripts\\python samples\\generate_samples.py

Drawing units: the PDF is drawn in millimetres with the origin at the BOTTOM-left (reportlab's convention).
The SVG uses millimetres with the origin at the TOP-left. Bounding boxes in expected.json are normalised to 0..1
with a top-left origin, the same convention the app uses.
"""

import json
import math
from pathlib import Path

import cv2
import numpy as np
import pymupdf
import trimesh
from reportlab.lib.pagesizes import A3, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parent
PAGE_W, PAGE_H = 420.0, 297.0  # A3 landscape in mm
SCAN_DPI = 200

# --------------------------------------------------------------------------------------------------------------
# The single source of truth for the bracket. Rev A and Rev B differ only here.
# --------------------------------------------------------------------------------------------------------------
BRACKET_TITLE = {
    "A": {"title": "MOUNTING BRACKET", "part_number": "BRK-100", "revision": "A", "material": "AL 6061-T6",
          "scale": "1:1", "units": "MM", "author": "J. SMITH", "date": "2026-01-15"},
    "B": {"title": "MOUNTING BRACKET", "part_number": "BRK-100", "revision": "B", "material": "AL 6061-T6",
          "scale": "1:1", "units": "MM", "author": "J. SMITH", "date": "2026-03-02"},
}

# (item_no, part_number, description, qty, material)
BRACKET_BOM = {
    "A": [
        ("1", "BRK-100", "BRACKET PLATE", 1, "AL 6061-T6"),
        ("2", "HA-200", "HINGE ASSEMBLY", 1, "ASSY"),
        ("2.1", "HP-210", "HINGE PIN", 2, "STEEL 1045"),
        ("2.2", "BU-220", "BUSHING", 2, "BRONZE C932"),
        ("3", "SC-M6", "SOCKET HEAD SCREW M6X20", 4, "STEEL 12.9"),
        ("4", "WA-M6", "FLAT WASHER M6", 4, "STEEL ZINC"),
    ],
    "B": [
        ("1", "BRK-100", "BRACKET PLATE", 1, "AL 6061-T6"),
        ("2", "HA-200", "HINGE ASSEMBLY", 1, "ASSY"),
        ("2.1", "HP-210", "HINGE PIN", 2, "STEEL 4140"),
        ("3", "SC-M6", "SOCKET HEAD SCREW M6X20", 6, "STEEL 12.9"),
        ("4", "WA-M6", "FLAT WASHER M6", 6, "STEEL ZINC"),
        ("5", "NT-M6", "NYLOC NUT M6", 2, "STEEL"),
    ],
}

BRACKET_NOTES = {
    "A": [
        "1. ALL DIMENSIONS IN MM UNLESS OTHERWISE STATED.",
        "2. REMOVE ALL BURRS AND SHARP EDGES.",
        "3. HOLE POSITIONS ARE CRITICAL.",
        "4. ANODIZE CLEAR PER MIL-A-8625 TYPE II.",
    ],
}
BRACKET_NOTES["B"] = BRACKET_NOTES["A"] + ["5. TORQUE SCREWS TO 10 NM."]

# Geometry of the front view (mm on paper, drawn 1:1).
PLATE_X0, PLATE_Y0, PLATE_H = 60.0, 140.0, 80.0
BRACKET_GEOM = {
    "A": {"width": 120.0, "fit": "H7", "chamfer": 2.0, "hole2": (-15.0, 15.0), "slot": False},
    "B": {"width": 125.0, "fit": "H8", "chamfer": 0.0, "hole2": (-30.0, 20.0), "slot": True},
}
SLOT_W, SLOT_H = 25.0, 10.0


def bracket_callouts(rev):
    """The callouts that appear on the bracket drawing, with the values a parser should get out of them."""
    g = BRACKET_GEOM[rev]
    w = g["width"]
    c = [
        dict(sheet=0, text=f"{w:.2f} ±0.10", kind="tolerance", nominal=w, tol_plus=0.1, tol_minus=-0.1,
             critical=False),
        dict(sheet=0, text="80.00 ±0.10", kind="tolerance", nominal=80.0, tol_plus=0.1, tol_minus=-0.1,
             critical=False, rotation=90),
        dict(sheet=0, text=f"4X Ø12.00 {g['fit']}", kind="fit", nominal=12.0, fit=g["fit"], critical=True),
        dict(sheet=0, text="R5.00 TYP", kind="dimension", nominal=5.0, critical=False),
        dict(sheet=0, text="THICKNESS 6.35 +0.05/-0.00", kind="bilateral", nominal=6.35, tol_plus=0.05,
             tol_minus=0.0, critical=False),
        dict(sheet=0, text="POS | Ø0.20 M | A | B", kind="gdt", nominal=None, tol_plus=0.2, critical=True),
    ]
    if g["chamfer"]:
        c.append(dict(sheet=0, text=f"2X C{g['chamfer']:.2f} CHAMFER", kind="dimension", nominal=g["chamfer"],
                      critical=False))
    if g["slot"]:
        c.append(dict(sheet=0, text=f"SLOT {SLOT_W:.2f} X {SLOT_H:.2f} ±0.05", kind="tolerance", nominal=SLOT_W,
                      tol_plus=0.05, tol_minus=-0.05, critical=False))
    for note in BRACKET_NOTES[rev]:
        c.append(dict(sheet=0, text=note, kind="note", critical="CRITICAL" in note))
    c += [
        dict(sheet=1, text="Ø24.00 +0.02/-0.00", kind="bilateral", nominal=24.0, tol_plus=0.02, tol_minus=0.0,
             critical=False),
        dict(sheet=1, text="M6X1.0 - 6H THRU", kind="thread", nominal=6.0, critical=False),
        dict(sheet=1, text="FLATNESS 0.05", kind="gdt", nominal=None, tol_plus=0.05, critical=True),
    ]
    return c


# --------------------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------------------
def norm_bbox_pdf(x0, y0, x1, y1):
    """mm box with bottom-left origin -> [x0, y0, x1, y1] normalised 0..1 with top-left origin."""
    return [round(x0 / PAGE_W, 4), round((PAGE_H - y1) / PAGE_H, 4),
            round(x1 / PAGE_W, 4), round((PAGE_H - y0) / PAGE_H, 4)]


def norm_bbox_svg(x0, y0, x1, y1):
    """mm box that already has a top-left origin -> normalised 0..1."""
    return [round(x0 / PAGE_W, 4), round(y0 / PAGE_H, 4), round(x1 / PAGE_W, 4), round(y1 / PAGE_H, 4)]


def bom_rows_to_dicts(rows):
    """Turn BOM tuples into the dicts expected.json stores. "2.1" gets parent "2" and level 1."""
    out = []
    for item, pn, name, qty, mat in rows:
        parent = item.rsplit(".", 1)[0] if "." in item else None
        out.append(dict(item_no=item, part_number=pn, name=name, qty=qty, material=mat, parent=parent,
                        level=item.count(".")))
    return out


def report(path):
    print(f"  wrote {path.name:<28} {path.stat().st_size / 1024:8.1f} KB")


# --------------------------------------------------------------------------------------------------------------
# PDF drawing primitives (the canvas is scaled so 1 unit = 1 mm)
# --------------------------------------------------------------------------------------------------------------
def set_font(c, size_pt, bold=False):
    c.setFont("Helvetica-Bold" if bold else "Helvetica", size_pt / mm)


def arrow(c, x, y, ux, uy, length=2.5, half=0.6):
    """Filled arrow head with its tip at (x, y), pointing along the unit vector (ux, uy)."""
    bx, by = x - ux * length, y - uy * length
    px, py = -uy * half, ux * half
    p = c.beginPath()
    p.moveTo(x, y)
    p.lineTo(bx + px, by + py)
    p.lineTo(bx - px, by - py)
    p.close()
    c.drawPath(p, stroke=0, fill=1)


def leader(c, fx, fy, tx, ty):
    """A leader line from the text anchor (tx, ty) to the feature point (fx, fy), with an arrow at the feature."""
    c.setLineWidth(0.18)
    c.line(tx, ty, fx, fy)
    d = math.hypot(fx - tx, fy - ty) or 1.0
    arrow(c, fx, fy, (fx - tx) / d, (fy - ty) / d)


def hdim(c, x1, x2, y_feature, y_dim, text, size_pt=8):
    """Horizontal dimension: extension lines, a dimension line with two arrows and the value centred above it."""
    c.setLineWidth(0.18)
    for x in (x1, x2):
        c.line(x, y_feature - 1.5, x, y_dim - 1.5)
    c.line(x1, y_dim, x2, y_dim)
    arrow(c, x1, y_dim, -1, 0)
    arrow(c, x2, y_dim, 1, 0)
    set_font(c, size_pt)
    c.drawCentredString((x1 + x2) / 2, y_dim + 1.0, text)


def vdim(c, y1, y2, x_feature, x_dim, text, size_pt=8):
    """Vertical dimension whose value is written rotated 90 degrees (reads bottom-to-top)."""
    c.setLineWidth(0.18)
    for y in (y1, y2):
        c.line(x_feature - 1.5, y, x_dim - 1.5, y)
    c.line(x_dim, y1, x_dim, y2)
    arrow(c, x_dim, y1, 0, -1)
    arrow(c, x_dim, y2, 0, 1)
    c.saveState()
    c.translate(x_dim - 1.0, (y1 + y2) / 2)
    c.rotate(90)
    set_font(c, size_pt)
    c.drawCentredString(0, 0, text)
    c.restoreState()


def center_mark(c, x, y, r):
    c.saveState()
    c.setLineWidth(0.13)
    c.setDash([3, 1, 0.6, 1])
    c.line(x - r - 2, y, x + r + 2, y)
    c.line(x, y - r - 2, x, y + r + 2)
    c.restoreState()


def ruled_table(c, x_edges, y_top, row_h, header, rows, size_pt=7):
    """Draw a ruled table: header row (bold) then data rows, every cell boxed, text left-aligned in each cell."""
    n = len(rows) + 1
    y_bottom = y_top - n * row_h
    c.setLineWidth(0.35)
    c.rect(x_edges[0], y_bottom, x_edges[-1] - x_edges[0], n * row_h)
    c.setLineWidth(0.18)
    for x in x_edges[1:-1]:
        c.line(x, y_bottom, x, y_top)
    for i in range(1, n):
        c.line(x_edges[0], y_top - i * row_h, x_edges[-1], y_top - i * row_h)
    for r, cells in enumerate([header] + rows):
        set_font(c, size_pt, bold=(r == 0))
        y = y_top - (r + 1) * row_h + row_h * 0.32
        for col, value in enumerate(cells):
            c.drawString(x_edges[col] + 1.2, y, str(value))
    return y_bottom


# Title block cells: (x0, x1, y0, y1, label, key). Bottom-right corner of the sheet.
TB_CELLS = [
    (250, 340, 34, 46, "TITLE", "title"), (340, 385, 34, 46, "PART NO.", "part_number"),
    (385, 410, 34, 46, "REV", "revision"),
    (250, 310, 22, 34, "MATERIAL", "material"), (310, 340, 22, 34, "SCALE", "scale"),
    (340, 370, 22, 34, "UNITS", "units"), (370, 410, 22, 34, "SHEET", "sheet"),
    (250, 330, 10, 22, "DRAWN BY", "author"), (330, 410, 10, 22, "DATE", "date"),
]


def title_block(c, values):
    """Ruled title block: a small label in the top-left corner of each cell and the big value below it."""
    c.setLineWidth(0.5)
    c.rect(250, 10, 160, 36)
    c.setLineWidth(0.25)
    for x0, x1, y0, y1, label, key in TB_CELLS:
        c.rect(x0, y0, x1 - x0, y1 - y0)
        set_font(c, 5)
        c.drawString(x0 + 1.0, y1 - 2.6, label)
        set_font(c, 9, bold=True)
        c.drawString(x0 + 2.0, y0 + 2.6, values[key])


def border(c):
    c.setLineWidth(0.7)
    c.rect(10, 10, PAGE_W - 20, PAGE_H - 20)


# --------------------------------------------------------------------------------------------------------------
# 1. Bracket PDF
# --------------------------------------------------------------------------------------------------------------
def plate_outline(c, x0, y0, w, h, r, ch):
    """Plate outline: R5 rounded bottom corners, chamfered top corners (if ch > 0)."""
    p = c.beginPath()
    p.moveTo(x0 + r, y0)
    p.lineTo(x0 + w - r, y0)
    p.arcTo(x0 + w - 2 * r, y0, x0 + w, y0 + 2 * r, startAng=-90, extent=90)
    p.lineTo(x0 + w, y0 + h - ch)
    if ch:
        p.lineTo(x0 + w - ch, y0 + h)
    p.lineTo(x0 + ch, y0 + h)
    if ch:
        p.lineTo(x0, y0 + h - ch)
    p.lineTo(x0, y0 + r)
    p.arcTo(x0, y0, x0 + 2 * r, y0 + 2 * r, startAng=180, extent=90)
    p.close()
    c.setLineWidth(0.5)
    c.drawPath(p, stroke=1, fill=0)


def hole_centres(rev):
    """Centres of the 4 holes (mm on paper). Hole 2 is bottom-right; Rev B moves it."""
    g = BRACKET_GEOM[rev]
    w, x0, y0 = g["width"], PLATE_X0, PLATE_Y0
    dx2, dy2 = g["hole2"]
    return [(x0 + 15, y0 + 15), (x0 + w + dx2, y0 + dy2), (x0 + 15, y0 + 65), (x0 + w - 15, y0 + 65)]


def slot_box(rev):
    w = BRACKET_GEOM[rev]["width"]
    cx, cy = PLATE_X0 + w / 2, PLATE_Y0 + PLATE_H / 2
    return cx - SLOT_W / 2, cy - SLOT_H / 2, cx + SLOT_W / 2, cy + SLOT_H / 2


def draw_bracket_sheet1(c, rev, tb):
    g = BRACKET_GEOM[rev]
    x0, y0, w, h = PLATE_X0, PLATE_Y0, g["width"], PLATE_H
    border(c)

    # Front view geometry
    plate_outline(c, x0, y0, w, h, 5.0, g["chamfer"])
    c.setLineWidth(0.35)
    for hx, hy in hole_centres(rev):
        c.circle(hx, hy, 6.0)
        center_mark(c, hx, hy, 6.0)
    if g["slot"]:
        sx0, sy0, sx1, sy1 = slot_box(rev)
        c.setLineWidth(0.35)
        c.roundRect(sx0, sy0, SLOT_W, SLOT_H, SLOT_H / 2)
    set_font(c, 8, bold=True)
    c.drawCentredString(x0 + w / 2, y0 - 32, "FRONT VIEW")

    # Dimensions
    hdim(c, x0, x0 + w, y0, y0 - 12, f"{w:.2f} ±0.10")
    vdim(c, y0, y0 + h, x0, x0 - 12, "80.00 ±0.10")
    set_font(c, 8)
    c.drawString(x0, y0 - 22, "THICKNESS 6.35 +0.05/-0.00")

    # Hole callout + GD&T frame (4 separate boxed cells)
    hx3, hy3 = hole_centres(rev)[2]
    set_font(c, 8)
    c.drawString(95, 236, f"4X Ø12.00 {g['fit']}")
    leader(c, hx3 + 4.24, hy3 + 4.24, 94, 237)
    cell_w = [10, 16, 7, 7]
    cell_t = ["POS", "Ø0.20 M", "A", "B"]
    fx = 95.0
    c.setLineWidth(0.25)
    set_font(c, 7)
    for cw, ct in zip(cell_w, cell_t):
        c.rect(fx, 228, cw, 5)
        c.drawCentredString(fx + cw / 2, 229.4, ct)
        fx += cw

    # R5 TYP at the bottom-right corner arc
    ax, ay = x0 + w - 5 + 5 * math.cos(math.radians(-45)), y0 + 5 + 5 * math.sin(math.radians(-45))
    set_font(c, 8)
    c.drawString(x0 + w + 10, y0 - 8, "R5.00 TYP")
    leader(c, ax, ay, x0 + w + 9.5, y0 - 6.5)

    if g["chamfer"]:
        ch = g["chamfer"]
        c.drawString(x0 + w + 8, y0 + h + 8, f"2X C{ch:.2f} CHAMFER")
        leader(c, x0 + w - ch / 2, y0 + h - ch / 2, x0 + w + 7.5, y0 + h + 9)
    if g["slot"]:
        sx0, sy0, sx1, sy1 = slot_box(rev)
        set_font(c, 8)
        c.drawString(x0 + w + 8, y0 + 50, f"SLOT {SLOT_W:.2f} X {SLOT_H:.2f} ±0.05")
        leader(c, sx1 - 2, sy1, x0 + w + 7.5, y0 + 51)

    # Notes block
    set_font(c, 8, bold=True)
    c.drawString(20, 95, "NOTES:")
    set_font(c, 7)
    for i, note in enumerate(BRACKET_NOTES[rev]):
        c.drawString(20, 95 - 4.5 * (i + 1), note)

    # BOM table, directly above the title block
    bom_x = [250, 262, 287, 345, 357, 410]
    rows = [[i, pn, d, q, m] for i, pn, d, q, m in BRACKET_BOM[rev]]
    ruled_table(c, bom_x, 92, 6, ["ITEM", "PART NO.", "DESCRIPTION", "QTY", "MATERIAL"], rows)

    title_block(c, {**tb, "sheet": "1 OF 2"})


def draw_bracket_sheet2(c, rev, tb):
    border(c)
    # Detail view: 60x60 plate with a Ø24 bore and an M6 tapped hole
    c.setLineWidth(0.5)
    c.rect(80, 140, 60, 60)
    c.setLineWidth(0.35)
    c.circle(110, 170, 12.0)
    center_mark(c, 110, 170, 12.0)
    c.circle(128, 152, 2.5)
    c.saveState()
    c.setLineWidth(0.18)
    p = c.beginPath()
    p.arc(125, 149, 131, 155, startAng=0, extent=270)  # thread: 3/4 circle
    c.drawPath(p, stroke=1, fill=0)
    c.restoreState()
    center_mark(c, 128, 152, 3.0)

    set_font(c, 8)
    c.drawString(150, 215, "Ø24.00 +0.02/-0.00")
    leader(c, 110 + 8.49, 170 + 8.49, 149.5, 216)
    c.drawString(150, 128, "M6X1.0 - 6H THRU")
    leader(c, 128 + 2.12, 152 - 2.12, 149.5, 129)
    c.drawString(80, 210, "FLATNESS 0.05")
    leader(c, 90, 200, 85, 208.5)
    set_font(c, 8, bold=True)
    c.drawCentredString(110, 120, "DETAIL A")

    title_block(c, {**tb, "sheet": "2 OF 2"})


def make_bracket_pdf(rev):
    path = OUT / f"bracket_rev{rev}.pdf"
    c = canvas.Canvas(str(path), pagesize=landscape(A3))
    c.setTitle(f"Mounting bracket Rev {rev}")
    tb = BRACKET_TITLE[rev]
    for draw in (draw_bracket_sheet1, draw_bracket_sheet2):
        c.saveState()
        c.scale(mm, mm)  # from here on, 1 unit = 1 mm
        draw(c, rev, tb)
        c.restoreState()
        c.showPage()
    c.save()
    report(path)
    return path


# --------------------------------------------------------------------------------------------------------------
# 2. Fake scan
# --------------------------------------------------------------------------------------------------------------
def make_scan(pdf_path, rev, seed):
    """Render sheet 1 at 200 DPI in grey, then blur it and add noise and specks like a cheap scanner would."""
    with pymupdf.open(pdf_path) as doc:
        pix = doc[0].get_pixmap(dpi=SCAN_DPI, colorspace=pymupdf.csGRAY)
        img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).astype(np.float32)
    rng = np.random.default_rng(seed)
    img = cv2.GaussianBlur(img, (3, 3), 0.8)
    img += rng.normal(0, 8, img.shape)
    ys = rng.integers(0, img.shape[0], 600)
    xs = rng.integers(0, img.shape[1], 600)
    img[ys, xs] = rng.integers(0, 90, 600)  # dark specks of dust
    img = np.clip(img, 0, 255).astype(np.uint8)
    path = OUT / f"bracket_rev{rev}_scan.png"
    cv2.imwrite(str(path), img)
    report(path)
    return path


# --------------------------------------------------------------------------------------------------------------
# 3. Floor plan SVG
# --------------------------------------------------------------------------------------------------------------
FLOOR_TITLE = {
    "A": {"title": "GROUND FLOOR PLAN", "part_number": "FP-001", "revision": "A", "scale": "1:100", "units": "MM",
          "material": "TIMBER FRAME", "author": "J. SMITH", "date": "2026-02-10"},
    "B": {"title": "GROUND FLOOR PLAN", "part_number": "FP-001", "revision": "B", "scale": "1:100", "units": "MM",
          "material": "TIMBER FRAME", "author": "J. SMITH", "date": "2026-04-20"},
}
FLOOR_TB_LABELS = [("TITLE", "title"), ("DWG NO", "part_number"), ("REV", "revision"), ("SCALE", "scale"),
                   ("UNITS", "units"), ("MATERIAL", "material"), ("DRAWN BY", "author"), ("DATE", "date")]
FLOOR_SCHEDULE = {
    "A": [("D1", "ENTRANCE DOOR 900X2100", 1, "SOLID OAK"), ("D2", "INTERIOR DOOR 800X2100", 2, "PINE"),
          ("W1", "WINDOW 1200X1200", 2, "UPVC")],
    "B": [("D1", "ENTRANCE DOOR 900X2100", 1, "SOLID OAK"), ("D2", "INTERIOR DOOR 800X2100", 3, "PINE"),
          ("W1", "WINDOW 1200X1200", 2, "ALUMINIUM")],
}
FLOOR_GEOM = {
    "A": {"wall_x": 140.0, "rooms": {"LIVING ROOM": (85, 80), "BATH": (85, 162), "KITCHEN": (197, 70),
                                    "BEDROOM": (197, 152)}, "extra_door": False},
    "B": {"wall_x": 150.0, "rooms": {"LIVING ROOM": (85, 80), "BATH": (85, 162), "KITCHEN": (200, 70),
                                    "STUDY": (200, 152)}, "extra_door": True},
}


def svg_door(hx, hy, w, sweep_up=True):
    """A door: the leaf as a line from the hinge, and its swing as a quarter-circle arc."""
    ey = hy - w if sweep_up else hy + w
    sweep = 0 if sweep_up else 1
    return (f'<line x1="{hx}" y1="{hy}" x2="{hx}" y2="{ey}" stroke="black" stroke-width="0.5"/>'
            f'<path d="M {hx + w} {hy} A {w} {w} 0 0 {sweep} {hx} {ey}" fill="none" stroke="black" '
            f'stroke-width="0.25"/>')


def svg_window(x0, x1, y):
    """A window in a horizontal wall: white gap, then three thin parallel lines."""
    return (f'<rect x="{x0}" y="{y - 2}" width="{x1 - x0}" height="4" fill="white"/>'
            + "".join(f'<line x1="{x0}" y1="{y + d}" x2="{x1}" y2="{y + d}" stroke="black" stroke-width="0.2"/>'
                      for d in (-1.5, 0, 1.5)))


def svg_text(x, y, text, size=3.5, bold=False, anchor="start"):
    weight = ' font-weight="bold"' if bold else ""
    text = text.replace("&", "&amp;")
    return (f'<text x="{x}" y="{y}" font-family="Helvetica, Arial, sans-serif" font-size="{size}"{weight} '
            f'text-anchor="{anchor}">{text}</text>')


def make_floorplan_svg(rev):
    g = FLOOR_GEOM[rev]
    wx = g["wall_x"]
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{PAGE_W:.0f}mm" height="{PAGE_H:.0f}mm" '
             f'viewBox="0 0 {PAGE_W:.0f} {PAGE_H:.0f}">',
             f'<rect x="0" y="0" width="{PAGE_W:.0f}" height="{PAGE_H:.0f}" fill="white"/>',
             '<rect x="10" y="10" width="400" height="277" fill="none" stroke="black" stroke-width="0.7"/>']

    # Walls: outer shell, one vertical interior wall (moves in Rev B), two horizontal interior walls
    wall = 'stroke="black" stroke-width="3" stroke-linecap="square"'
    parts.append(f'<rect x="30" y="30" width="220" height="160" fill="none" {wall}/>')
    parts.append(f'<line x1="{wx}" y1="30" x2="{wx}" y2="190" {wall}/>')
    parts.append(f'<line x1="30" y1="130" x2="{wx}" y2="130" {wall}/>')
    parts.append(f'<line x1="{wx}" y1="110" x2="250" y2="110" {wall}/>')

    # Door gaps (white) then doors. D1 entrance in the bottom wall; two D2 interior doors (+ one more in Rev B).
    def gap(x0, y0, w, h):
        parts.append(f'<rect x="{x0}" y="{y0}" width="{w}" height="{h}" fill="white"/>')

    gap(60, 188, 10, 4)
    parts.append(svg_door(60, 190, 10, sweep_up=True))
    gap(200, 108, 9, 4)
    parts.append(svg_door(200, 110, 9, sweep_up=False))
    gap(wx - 2, 60, 4, 9)
    parts.append(f'<line x1="{wx}" y1="60" x2="{wx + 9}" y2="60" stroke="black" stroke-width="0.5"/>'
                 f'<path d="M {wx} 69 A 9 9 0 0 0 {wx + 9} 60" fill="none" stroke="black" stroke-width="0.25"/>')
    if g["extra_door"]:
        gap(90, 128, 9, 4)
        parts.append(svg_door(90, 130, 9, sweep_up=False))

    # Windows (W1) in the top wall
    parts.append(svg_window(60, 90, 30))
    parts.append(svg_window(180, 210, 30))

    for name, (x, y) in g["rooms"].items():
        parts.append(svg_text(x, y, name, size=4, bold=True, anchor="middle"))

    # Door/window schedule: ruled table
    xs = [270, 285, 345, 360, 400]
    top, row_h = 38, 7
    rows = FLOOR_SCHEDULE[rev]
    n = len(rows) + 1
    parts.append(svg_text(270, 34, "DOOR & WINDOW SCHEDULE", size=4, bold=True))
    parts.append(f'<rect x="{xs[0]}" y="{top}" width="{xs[-1] - xs[0]}" height="{n * row_h}" fill="none" '
                 f'stroke="black" stroke-width="0.35"/>')
    for x in xs[1:-1]:
        parts.append(f'<line x1="{x}" y1="{top}" x2="{x}" y2="{top + n * row_h}" stroke="black" '
                     f'stroke-width="0.18"/>')
    for i in range(1, n):
        y = top + i * row_h
        parts.append(f'<line x1="{xs[0]}" y1="{y}" x2="{xs[-1]}" y2="{y}" stroke="black" stroke-width="0.18"/>')
    for r, cells in enumerate([("ITEM", "DESCRIPTION", "QTY", "MATERIAL")] + rows):
        y = top + (r + 1) * row_h - 2.2
        for col, value in enumerate(cells):
            parts.append(svg_text(xs[col] + 1.2, y, str(value), size=3, bold=(r == 0)))

    # Title block: "LABEL: VALUE" lines in a box
    tb = FLOOR_TITLE[rev]
    parts.append('<rect x="270" y="200" width="140" height="87" fill="none" stroke="black" stroke-width="0.5"/>')
    for i, (label, key) in enumerate(FLOOR_TB_LABELS):
        parts.append(svg_text(275, 212 + i * 9.5, f"{label}: {tb[key]}", size=4))

    parts.append("</svg>")
    path = OUT / f"floorplan_rev{rev}.svg"
    path.write_text("\n".join(parts), encoding="utf-8")
    report(path)
    return path


# --------------------------------------------------------------------------------------------------------------
# 4. Meshes
# --------------------------------------------------------------------------------------------------------------
BOSS_R, BOSS_H = 10.0, 15.0


def make_block_stl(rev):
    """Rev A: 100x60x20 box. Rev B: 100x60x30 box with a Ø20x15 boss on top (two closed meshes joined)."""
    if rev == "A":
        mesh = trimesh.creation.box(extents=[100, 60, 20])
        mesh.apply_translation([50, 30, 10])
    else:
        box = trimesh.creation.box(extents=[100, 60, 30])
        box.apply_translation([50, 30, 15])
        boss = trimesh.creation.cylinder(radius=BOSS_R, height=BOSS_H, sections=64)
        boss.apply_translation([50, 30, 30 + BOSS_H / 2])
        mesh = trimesh.util.concatenate([box, boss])
    path = OUT / f"block_rev{rev}.stl"
    mesh.export(path)
    report(path)
    return path, mesh


# --------------------------------------------------------------------------------------------------------------
# 5. Ground truth
# --------------------------------------------------------------------------------------------------------------
def title_diff(a, b):
    return [dict(field=k, old=a[k], new=b[k]) for k in a if a[k] != b[k]]


def bom_diff(a_rows, b_rows):
    a = {r["item_no"]: r for r in a_rows}
    b = {r["item_no"]: r for r in b_rows}
    changed = [dict(item_no=k, field=f, old=a[k][f], new=b[k][f])
               for k in a if k in b for f in ("part_number", "name", "qty", "material") if a[k][f] != b[k][f]]
    return dict(changed=changed, added=[k for k in b if k not in a], removed=[k for k in a if k not in b])


def build_expected(meshes):
    bom = {rev: bom_rows_to_dicts(BRACKET_BOM[rev]) for rev in "AB"}
    tb = {rev: [{**BRACKET_TITLE[rev], "sheet": f"{i + 1} OF 2"} for i in range(2)] for rev in "AB"}
    callouts = {rev: bracket_callouts(rev) for rev in "AB"}
    texts_a = {c["text"] for c in callouts["A"]}
    texts_b = {c["text"] for c in callouts["B"]}

    ga, gb = BRACKET_GEOM["A"], BRACKET_GEOM["B"]
    h2a, h2b = hole_centres("A")[1], hole_centres("B")[1]
    # Hole 4 sits 15 mm in from the right edge, so widening the plate 120 -> 125 moves it 5 mm right too.
    h4a, h4b = hole_centres("A")[3], hole_centres("B")[3]
    xa1, xb1 = PLATE_X0 + ga["width"], PLATE_X0 + gb["width"]

    def hole_box(c):
        return norm_bbox_pdf(c[0] - 6, c[1] - 6, c[0] + 6, c[1] + 6)

    bracket_regions = [
        dict(what="slot", kind="added", sheet=0, bbox=norm_bbox_pdf(*slot_box("B"))),
        dict(what="hole 2 (old position)", kind="moved", sheet=0, bbox=hole_box(h2a)),
        dict(what="hole 2 (new position)", kind="moved", sheet=0, bbox=hole_box(h2b)),
        dict(what="hole 4 (old position, follows the right edge)", kind="moved", sheet=0, bbox=hole_box(h4a)),
        dict(what="hole 4 (new position, follows the right edge)", kind="moved", sheet=0, bbox=hole_box(h4b)),
        dict(what="top chamfers", kind="removed", sheet=0,
             bbox=norm_bbox_pdf(PLATE_X0, PLATE_Y0 + PLATE_H - 3, xa1, PLATE_Y0 + PLATE_H + 1)),
        dict(what="right edge (length 120 -> 125)", kind="modified", sheet=0,
             bbox=norm_bbox_pdf(xa1 - 1, PLATE_Y0, xb1 + 1, PLATE_Y0 + PLATE_H)),
    ]

    fa, fb = FLOOR_GEOM["A"], FLOOR_GEOM["B"]
    floor_bom = {rev: [dict(item_no=i, part_number=None, name=d, qty=q, material=m, parent=None, level=0)
                       for i, d, q, m in FLOOR_SCHEDULE[rev]] for rev in "AB"}

    mesh_info = {}
    for rev, mesh in meshes.items():
        ext = (mesh.bounds[1] - mesh.bounds[0]).round(3).tolist()
        mesh_info[rev] = dict(extents=ext, volume=round(float(mesh.volume), 1), watertight=bool(mesh.is_watertight),
                              bounds=mesh.bounds.round(3).tolist())

    return {
        "_about": "Ground truth for the sample pack. Generated by generate_samples.py; do not edit by hand. "
                  "bbox values are normalised 0..1 with a top-left origin.",
        "bracket": {
            "files": {"A": "bracket_revA.pdf", "B": "bracket_revB.pdf"},
            "page_count": 2,
            "page_size_mm": [PAGE_W, PAGE_H],
            "title_block": tb,
            "bom": bom,
            "callouts": callouts,
            "rotated_text": {"text": "80.00 ±0.10", "rotation": 90, "sheet": 0},
            "gdt_frame": {"text": "POS | Ø0.20 M | A | B", "cells": ["POS", "Ø0.20 M", "A", "B"], "tolerance": 0.2},
            "not_callouts": ["FLAT WASHER M6", "NOTES:", "1", "2.1"],
            "diff": {
                "title_block": title_diff(BRACKET_TITLE["A"], BRACKET_TITLE["B"]),
                "bom": bom_diff(bom["A"], bom["B"]),
                "callouts": {
                    "modified": [
                        dict(old=f"{ga['width']:.2f} ±0.10", new=f"{gb['width']:.2f} ±0.10", critical=False),
                        dict(old="4X Ø12.00 H7", new="4X Ø12.00 H8", critical=True),
                    ],
                    # "R5.00 TYP" is written just right of the plate, so it moves with the right edge.
                    "moved": ["R5.00 TYP"],
                    "added": sorted(texts_b - texts_a - {f"{gb['width']:.2f} ±0.10", "4X Ø12.00 H8"}),
                    "removed": sorted(texts_a - texts_b - {f"{ga['width']:.2f} ±0.10", "4X Ø12.00 H7"}),
                },
                "geometry_regions": bracket_regions,
            },
        },
        "bracket_scan": {
            "files": {"A": "bracket_revA_scan.png", "B": "bracket_revB_scan.png"},
            "dpi": SCAN_DPI,
            # [width, height] read back from the written file (PyMuPDF rounds the page size up to whole pixels)
            "image_size_px": list(cv2.imread(str(OUT / "bracket_revA_scan.png"), cv2.IMREAD_GRAYSCALE).shape[::-1]),
            "title_block": {rev: {**BRACKET_TITLE[rev], "sheet": "1 OF 2"} for rev in "AB"},
            "bom": bom,
            "diff": {"title_block": title_diff(BRACKET_TITLE["A"], BRACKET_TITLE["B"]),
                     "bom": bom_diff(bom["A"], bom["B"]),
                     "geometry_regions": bracket_regions},
        },
        "floorplan": {
            "files": {"A": "floorplan_revA.svg", "B": "floorplan_revB.svg"},
            "page_count": 1,
            "title_block": {rev: FLOOR_TITLE[rev] for rev in "AB"},
            "title_block_material_is_not": "SOLID OAK",
            "bom": floor_bom,
            "rooms": {rev: sorted(FLOOR_GEOM[rev]["rooms"]) for rev in "AB"},
            "diff": {
                "title_block": title_diff(FLOOR_TITLE["A"], FLOOR_TITLE["B"]),
                "bom": bom_diff(floor_bom["A"], floor_bom["B"]),
                "text": {"modified": [dict(old="BEDROOM", new="STUDY")]},
                "geometry_regions": [
                    dict(what="interior wall moved x 140 -> 150", kind="moved", sheet=0,
                         bbox=norm_bbox_svg(fa["wall_x"] - 2, 30, fb["wall_x"] + 11, 190)),
                    dict(what="new D2 door", kind="added", sheet=0, bbox=norm_bbox_svg(89, 128, 100, 140)),
                ],
            },
        },
        "block": {
            "files": {"A": "block_revA.stl", "B": "block_revB.stl"},
            "mesh": mesh_info,
            "diff": {
                "extents_delta": [round(b - a, 3) for a, b in zip(mesh_info["A"]["extents"],
                                                                  mesh_info["B"]["extents"])],
                "volume_delta": round(mesh_info["B"]["volume"] - mesh_info["A"]["volume"], 1),
                "added_regions_3d": [
                    dict(what="box raised 20 -> 30", bounds=[[0, 0, 20], [100, 60, 30]]),
                    dict(what="cylinder boss Ø20x15", bounds=[[40, 20, 30], [60, 40, 45]]),
                ],
            },
        },
    }


def main():
    print(f"Writing samples to {OUT}")
    for i, rev in enumerate("AB"):
        pdf = make_bracket_pdf(rev)
        make_scan(pdf, rev, seed=100 + i)
        make_floorplan_svg(rev)
    meshes = {rev: make_block_stl(rev)[1] for rev in "AB"}
    path = OUT / "expected.json"
    path.write_text(json.dumps(build_expected(meshes), indent=2, ensure_ascii=False), encoding="utf-8")
    report(path)


if __name__ == "__main__":
    main()
