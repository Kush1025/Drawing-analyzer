"""Ingest: turn an uploaded drawing into per-sheet raw material that every later step reads.

This is the "programmatic first" half of the hybrid design. For each sheet (page) it saves, in
``data/renders/<doc_id>/``:

- ``sheet_<i>.png``: the picture shown in the browser (DISPLAY_DPI, capped at MAX_DISPLAY_PX on the long side).
- ``sheet_<i>.json``: words, segments (phrases), drawing primitives and ruling lines, in the sheet's native units
  with a top-left origin (see textutils.py for the word/segment format).

Two routes, chosen by file extension:

1. Vector (PDF, SVG). PyMuPDF opens both. Text comes from ``page.get_text("rawdict")``: like "dict" but with a box
   for every character, so spans can be split into words with exact boxes. Each line's ``dir`` vector tells us
   whether the text is rotated. Line-work comes from ``page.get_drawings()``:
   - every path becomes a *primitive* ``{bbox, shape, kind}``; ``shape`` is a hash of the path's coordinates
     measured from its own top-left corner, so the same hole drawn somewhere else has the same shape (the diff
     uses this to say "moved" instead of "removed + added");
   - straight horizontal/vertical strokes (and the edges of stroked rectangles) become *ruling lines*; table
     parsers use them to find column boundaries.
   A PDF page with fewer than 5 words but with an embedded image is a scanned page: it is rendered at CROP_DPI
   and OCR'd (ocr.py), and the boxes are scaled back to PDF points. ``text_source = "ocr"``.
2. Image (PNG, JPG, TIFF incl. multi-page): one sheet per image page, sizes in pixels, ``text_source = "ocr"``.
   Words come from OCR at full resolution; table grid lines from morphology (ocr.detect_grid_lines).

Ingest does not touch the database. ``ingest()`` returns a summary whose sheet fields match the ``Sheet`` model;
the job runner stores them.

``crop_png()`` re-renders just one region at high DPI (vector) or cuts it from the full-resolution original (image).
OCR cell re-reads and the optional LLM fallback use it, so they never need a whole sheet.

Known limitation: PDF pages with a /Rotate attribute are not handled specially yet.

Try it:  python -m app.pipeline.ingest ../samples/bracket_revA.pdf demo
"""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from app import config
from app.pipeline import ocr
from app.pipeline.textutils import group_segments, rot_from_dir

VECTOR_EXT = {".pdf", ".svg"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
SCAN_MIN_WORDS = 5       # a PDF page with fewer words than this but with an image is treated as a scan
RULING_MIN_LEN = 5.0     # shortest straight stroke (pt) kept as a ruling line
SHAPE_QUANTUM = 0.5      # coordinates are rounded to this (pt) before hashing a primitive's shape


# ------------------------------------------------------------------------------------------------------------
# Small file helpers
# ------------------------------------------------------------------------------------------------------------
def write_json_atomic(path: Path, data) -> None:
    """Write JSON to a temp file, then rename it over the target, so a crash never leaves half a file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # On Windows a virus scanner or indexer can hold a just-written file for a moment, making the rename fail
    # with PermissionError. Retry briefly before giving up.
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.05 * 2 ** attempt)


def sheet_dir(doc_id) -> Path:
    return config.RENDER_DIR / str(doc_id)


def load_sheet(doc_id, index: int) -> dict:
    """Read back the JSON that ingest saved for one sheet."""
    return json.loads((sheet_dir(doc_id) / f"sheet_{index}.json").read_text(encoding="utf-8"))


def _r(v: float) -> float:
    return round(float(v), 2)


# ------------------------------------------------------------------------------------------------------------
# Vector route
# ------------------------------------------------------------------------------------------------------------
def _page_words(page) -> list[dict]:
    """Split every text span into words (on whitespace) with exact boxes from the per-character boxes."""
    words = []
    for block in page.get_text("rawdict")["blocks"]:
        if block.get("type", 0) != 0:      # 1 = image block
            continue
        for line in block["lines"]:
            rot = rot_from_dir(line["dir"])
            for span in line["spans"]:
                chars = []
                for ch in span["chars"] + [None]:      # None flushes the last word
                    if ch is None or ch["c"].isspace():
                        if chars:
                            boxes = [c["bbox"] for c in chars]
                            words.append({
                                "text": "".join(c["c"] for c in chars),
                                "bbox": [_r(min(b[0] for b in boxes)), _r(min(b[1] for b in boxes)),
                                         _r(max(b[2] for b in boxes)), _r(max(b[3] for b in boxes))],
                                "rot": rot,
                                "conf": 1.0,
                                "size": _r(span["size"]),
                            })
                            chars = []
                    else:
                        chars.append(ch)
    return words


def _item_points(item) -> list:
    """All points of one drawing item ("l" line, "c" curve, "re" rectangle, "qu" quad)."""
    pts = []
    for v in item[1:]:
        if isinstance(v, pymupdf.Point):
            pts.append(v)
        elif isinstance(v, pymupdf.Rect):
            pts += [v.tl, v.br]
        elif isinstance(v, pymupdf.Quad):
            pts += [v.ul, v.ur, v.lr, v.ll]
    return pts


def _primitives(drawings) -> list[dict]:
    """One primitive per drawing path. shape = hash of its coordinates relative to its own bbox (translation-free)."""
    def q(v):
        return round(v / SHAPE_QUANTUM) * SHAPE_QUANTUM

    prims = []
    for d in drawings:
        r = d["rect"]
        parts = [d.get("type", "")]
        for item in d["items"]:
            parts.append(item[0] + ",".join(f"{q(p.x - r.x0):g}:{q(p.y - r.y0):g}" for p in _item_points(item)))
        prims.append({
            "bbox": [_r(r.x0), _r(r.y0), _r(r.x1), _r(r.y1)],
            "shape": hashlib.sha1("|".join(parts).encode()).hexdigest()[:16],
            "kind": d.get("type", ""),     # "s" stroke, "f" fill, "fs" both
        })
    return prims


def vector_items(path, sheet_index: int) -> list[dict]:
    """Every single drawing item of one vector page (for the revision diff), finer than ``primitives``.

    One path can hold a whole outline, so the diff needs its pieces: each line, curve, rectangle edge and quad edge
    becomes ``{kind: "l"|"c", pts, bbox, shape}``. ``shape`` is translation-free (relative coordinates, rounded to
    SHAPE_QUANTUM); a line's two ends are sorted so the drawing direction doesn't matter. Fill-only paths are kept
    as one ``"f"`` item each (their bbox), since a filled area can't be split into strokes.
    """
    def q(v):
        return round(v / SHAPE_QUANTUM) * SHAPE_QUANTUM

    items = []

    def add(kind, pts):
        if kind == "l":
            pts = sorted(pts, key=lambda p: (round(p[0], 1), round(p[1], 1)))
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        x0, y0 = min(xs), min(ys)
        shape = kind + ";".join(f"{q(x - x0):g}:{q(y - y0):g}" for x, y in pts)
        items.append({"kind": kind, "pts": [[_r(x), _r(y)] for x, y in pts],
                      "bbox": [_r(x0), _r(y0), _r(max(xs)), _r(max(ys))], "shape": shape})

    with pymupdf.open(path) as doc:
        for d in doc[sheet_index].get_drawings():
            if d.get("type") == "f":
                r = d["rect"]
                pts = [(r.x0, r.y0), (r.x1, r.y1)]
                add("f", pts)
                continue
            for item in d["items"]:
                pts = [(p.x, p.y) for p in _item_points(item)]
                if item[0] == "l":
                    add("l", pts)
                elif item[0] == "c":
                    add("c", pts)
                elif item[0] in ("re", "qu"):
                    if item[0] == "re":
                        (ax, ay), (bx, by) = pts
                        pts = [(ax, ay), (bx, ay), (bx, by), (ax, by)]
                    for k in range(4):
                        add("l", [pts[k], pts[(k + 1) % 4]])
    return items


def _merge_rulings(lines, tol=1.0) -> list[list[float]]:
    """Merge collinear pieces [pos, start, end] that touch or overlap into one longer line."""
    merged = []
    for pos, a, b in sorted(lines):
        last = merged[-1] if merged else None
        if last and abs(pos - last[0]) <= tol and a <= last[2] + tol:
            last[2] = max(last[2], b)
        else:
            merged.append([pos, a, b])
    return merged


def _rulings(drawings) -> dict:
    """Straight horizontal/vertical stroked lines, incl. rectangle edges -> {"h": [[x0,y,x1]], "v": [[x,y0,y1]]}.

    Fill-only paths (e.g. white masks, arrow heads) are ignored: they are not visible rules.
    """
    h, v = [], []

    def add(p1, p2):
        dx, dy = abs(p2.x - p1.x), abs(p2.y - p1.y)
        if dy < 0.5 and dx >= RULING_MIN_LEN:
            h.append([(p1.y + p2.y) / 2, min(p1.x, p2.x), max(p1.x, p2.x)])
        elif dx < 0.5 and dy >= RULING_MIN_LEN:
            v.append([(p1.x + p2.x) / 2, min(p1.y, p2.y), max(p1.y, p2.y)])

    for d in drawings:
        if "s" not in d.get("type", ""):
            continue
        for item in d["items"]:
            if item[0] == "l":
                add(item[1], item[2])
            elif item[0] == "re":
                rc = item[1]
                add(rc.tl, rc.tr)
                add(rc.bl, rc.br)
                add(rc.tl, rc.bl)
                add(rc.tr, rc.br)
    return {
        "h": [[_r(a), _r(pos), _r(b)] for pos, a, b in _merge_rulings(h)],
        "v": [[_r(pos), _r(a), _r(b)] for pos, a, b in _merge_rulings(v)],
    }


def _display_dpi(width_pt: float, height_pt: float) -> float:
    """DISPLAY_DPI, lowered if needed so the longest side stays within MAX_DISPLAY_PX."""
    longest_px = max(width_pt, height_pt) / 72.0 * config.DISPLAY_DPI
    if longest_px <= config.MAX_DISPLAY_PX:
        return config.DISPLAY_DPI
    return config.MAX_DISPLAY_PX * 72.0 / max(width_pt, height_pt)


def _ocr_pdf_page(page):
    """Scanned PDF page: render at CROP_DPI, OCR it, and scale boxes/rulings from pixels back to PDF points."""
    pix = page.get_pixmap(dpi=config.CROP_DPI, colorspace=pymupdf.csGRAY)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width)
    k = 72.0 / config.CROP_DPI
    words = [{**w, "bbox": [_r(v * k) for v in w["bbox"]], "size": _r(w["size"] * k)} for w in ocr.ocr_image(img)]
    grid = ocr.detect_grid_lines(img)
    rulings = {key: [[_r(v * k) for v in line] for line in lines] for key, lines in grid.items()}
    return words, rulings


def _ingest_vector(path: Path, out: Path) -> list[dict]:
    sheets = []
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc):
            words = _page_words(page)
            is_scan = len(words) < SCAN_MIN_WORDS and bool(page.get_images())
            drawings = page.get_drawings()
            if is_scan:
                words, rulings = _ocr_pdf_page(page)
            else:
                rulings = _rulings(drawings)

            pix = page.get_pixmap(dpi=_display_dpi(page.rect.width, page.rect.height))
            png = out / f"sheet_{i}.png"
            pix.save(png)

            sheet = {
                "index": i,
                "width": _r(page.rect.width),
                "height": _r(page.rect.height),
                "units": "pt",
                "text_source": "ocr" if is_scan else "vector",
                "image": png.name,
                "image_w": pix.width,
                "image_h": pix.height,
                "words": words,
                "segments": group_segments(words),
                "primitives": _primitives(drawings),
                "rulings": rulings,
            }
            write_json_atomic(out / f"sheet_{i}.json", sheet)
            sheets.append(sheet)
    return sheets


# ------------------------------------------------------------------------------------------------------------
# Image route
# ------------------------------------------------------------------------------------------------------------
def read_image_pages(path: Path) -> list[np.ndarray]:
    """Every page of an image file as an 8-bit array (multi-page TIFF -> several pages).

    Reads the bytes ourselves and decodes them in memory, because cv2.imread can't open Windows paths with
    non-ASCII characters.
    """
    buf = np.fromfile(str(path), dtype=np.uint8)
    ok, pages = cv2.imdecodemulti(buf, cv2.IMREAD_UNCHANGED)
    if not ok or not pages:
        img = cv2.imdecode(buf, cv2.IMREAD_UNCHANGED)
        if img is None:
            raise ValueError(f"cannot read image: {path.name}")
        pages = [img]
    out = []
    for img in pages:
        if img.dtype != np.uint8:                      # e.g. 16-bit TIFF
            img = cv2.convertScaleAbs(img, alpha=255.0 / max(1, int(img.max())))
        out.append(flatten_alpha(img))
    return out


def flatten_alpha(img: np.ndarray) -> np.ndarray:
    """A PNG with transparency -> the same drawing on white paper (3 channels).

    Transparent pixels usually hide black, so ignoring the alpha channel would turn the background black.
    """
    if img.ndim != 3 or img.shape[2] != 4:
        return img
    alpha = img[..., 3:4].astype(np.float32) / 255.0
    return (img[..., :3].astype(np.float32) * alpha + 255.0 * (1.0 - alpha)).round().astype(np.uint8)


def _ingest_image(path: Path, out: Path) -> list[dict]:
    sheets = []
    for i, img in enumerate(read_image_pages(path)):
        h, w = img.shape[:2]
        scale = min(1.0, config.MAX_DISPLAY_PX / max(w, h))
        disp = img if scale == 1.0 else cv2.resize(img, (round(w * scale), round(h * scale)),
                                                   interpolation=cv2.INTER_AREA)
        png = out / f"sheet_{i}.png"
        ok, enc = cv2.imencode(".png", disp)
        if not ok:
            raise ValueError(f"cannot encode display PNG for {path.name}")
        png.write_bytes(enc.tobytes())

        words = ocr.ocr_image(img)    # full resolution, not the display copy
        sheet = {
            "index": i,
            "width": w,
            "height": h,
            "units": "px",
            "text_source": "ocr",
            "image": png.name,
            "image_w": disp.shape[1],
            "image_h": disp.shape[0],
            "words": words,
            "segments": group_segments(words),
            "primitives": [],
            "rulings": ocr.detect_grid_lines(img),
        }
        write_json_atomic(out / f"sheet_{i}.json", sheet)
        sheets.append(sheet)
    return sheets


# ------------------------------------------------------------------------------------------------------------
# Public API
# ------------------------------------------------------------------------------------------------------------
def file_kind(path) -> str:
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    if ext == ".svg":
        return "svg"
    if ext in IMAGE_EXT:
        return "image"
    raise ValueError(f"ingest does not handle '{ext}' files")


def ingest(path, doc_id) -> dict:
    """Ingest one file. Writes sheet_<i>.png/.json under data/renders/<doc_id>/ and returns a summary."""
    path = Path(path)
    kind = file_kind(path)
    config.ensure_dirs()
    out = sheet_dir(doc_id)
    out.mkdir(parents=True, exist_ok=True)

    sheets = _ingest_vector(path, out) if kind in ("pdf", "svg") else _ingest_image(path, out)
    return {
        "kind": kind,
        "page_count": len(sheets),
        "sheets": [{
            "index": s["index"], "width": s["width"], "height": s["height"],
            "image_path": str(out / s["image"]), "image_w": s["image_w"], "image_h": s["image_h"],
            "text_source": s["text_source"],
        } for s in sheets],
    }


def crop_png(path, sheet: int, bbox, dpi: int = config.CROP_DPI) -> bytes:
    """PNG bytes of one region of a sheet. bbox is normalised 0..1 with a top-left origin.

    Vector files are re-rendered at `dpi`, so small text stays sharp. Images are cut from the full-resolution
    original (an image can't gain detail, so `dpi` is ignored there).
    """
    path = Path(path)
    x0, y0, x1, y1 = bbox
    if file_kind(path) == "image":
        img = read_image_pages(path)[sheet]
        h, w = img.shape[:2]
        crop = img[int(y0 * h):max(int(y0 * h) + 1, round(y1 * h)), int(x0 * w):max(int(x0 * w) + 1, round(x1 * w))]
        ok, enc = cv2.imencode(".png", crop)
        if not ok:
            raise ValueError("cannot encode crop")
        return enc.tobytes()

    with pymupdf.open(path) as doc:
        page = doc[sheet]
        r = page.rect
        clip = pymupdf.Rect(r.x0 + x0 * r.width, r.y0 + y0 * r.height, r.x0 + x1 * r.width, r.y0 + y1 * r.height)
        return page.get_pixmap(clip=clip, dpi=dpi).tobytes("png")


# ------------------------------------------------------------------------------------------------------------
# Quick look from the command line
# ------------------------------------------------------------------------------------------------------------
def _main(argv) -> None:
    if not argv:
        print("usage: python -m app.pipeline.ingest <file> [doc_id]")
        return
    sys.stdout.reconfigure(encoding="utf-8")   # so ± and Ø print correctly in a Windows console
    doc_id = argv[1] if len(argv) > 1 else "demo"
    summary = ingest(argv[0], doc_id)
    print(f"{argv[0]}: kind={summary['kind']}, {summary['page_count']} sheet(s) -> {sheet_dir(doc_id)}")
    rotated = []
    for s in summary["sheets"]:
        data = load_sheet(doc_id, s["index"])
        print(f"\n--- sheet {s['index']}: {data['width']} x {data['height']} {data['units']}, "
              f"text={data['text_source']}, {len(data['words'])} words, {len(data['segments'])} segments, "
              f"{len(data['primitives'])} primitives, rulings h={len(data['rulings']['h'])} "
              f"v={len(data['rulings']['v'])}, display {data['image_w']}x{data['image_h']} px")
        for seg in data["segments"]:
            print(f"  {(seg['text'], seg['rot'])!r}")
            if seg["rot"]:
                rotated.append((s["index"], seg["text"], seg["rot"]))
    print("\nRotated segments:")
    for sheet, text, rot in rotated or [("-", "(none)", "")]:
        print(f"  sheet {sheet}: {(text, rot)!r}")


if __name__ == "__main__":
    _main(sys.argv[1:])
