"""OCR for raster drawings (scans, photos, PNG/JPG/TIFF) with Tesseract.

Goal: turn an image into the same word dicts that vector ingest produces (see textutils.py), so every later parser
works on scans without knowing the difference. Boxes are in image pixels, top-left origin.

How it works
------------
1. Preprocess: grayscale -> Otsu threshold (picks the best black/white cut-off automatically). A median blur was
   tried first but it erased decimal points (see ``preprocess``). Then long horizontal and vertical lines are found with a morphological
   "opening" using a long, thin kernel: only shapes at least that long survive, and letters are much shorter.
   Those lines are painted white. Table borders otherwise make Tesseract skip whole cells.
   The same line masks give us the table grid lines (``detect_grid_lines``), which the BOM parser needs.
2. Tiles: a big drawing is OCR'd at full resolution in overlapping tiles (OCR_TILE_PX, OCR_TILE_OVERLAP). Scaling
   it down would lose small tolerance text. Every tile owns a "core": its area minus half the overlap on each side
   it shares with a neighbour. A word is kept only from the tile whose core contains the word's centre, so words
   in an overlap are not counted twice.
   Tesseract runs with --oem 1 (neural-net engine) --psm 11 (sparse text: find text anywhere, in any order),
   which suits drawings much better than the default "page of paragraphs" mode.
3. Rotated pass: Tesseract reads horizontal text only. We rotate the image 90 degrees clockwise, so text that reads
   bottom-to-top becomes horizontal, OCR it again, and map the boxes back (rot = 90). Normal text read sideways in
   that pass gives junk, so a rotated word is only kept if its box is clearly taller than wide in the original
   image. First-pass words under a kept rotated word are dropped (they were the garbled sideways reading).
4. Clean-up: confidence becomes 0..1, empty words and low-confidence specks are dropped, and common OCR mistakes
   are fixed (``fix_ocr_text``: "£" -> "±", "@12" -> "Ø12").

``ocr_cell`` reads a single table cell (e.g. a lone quantity digit that sparse mode missed): it upscales 2x, median-
blurs away dust specks (safe at 2x, see the function), and reads it as one line (--psm 7).
"""
import re

import cv2
import numpy as np
import pytesseract

from app import config

if config.TESSERACT_CMD:
    pytesseract.pytesseract.tesseract_cmd = config.TESSERACT_CMD

PAGE_CONFIG = "--oem 1 --psm 11"
CELL_CONFIG = "--oem 1 --psm 7"
MIN_CONF = 0.2                 # words below this confidence are dropped
ROT_MIN_CONF = 0.5             # rotated-pass words need to be more certain (sideways junk is common)
ROT_MIN_PX = 8                 # ...and at least this thick across (thinner = a colon or line read sideways)

# Common OCR misreads on engineering drawings: (pattern, replacement). Add new ones here.
FIXES = [
    (re.compile("£"), "±"),
    (re.compile(r"@(?=\d)"), "Ø"),
]

_checked = False


def _ensure_tesseract() -> None:
    """Fail early with a helpful message if the Tesseract program can't be found."""
    global _checked
    if _checked:
        return
    try:
        pytesseract.get_tesseract_version()
    except pytesseract.TesseractNotFoundError as e:
        raise RuntimeError("Tesseract not found. Install it and add it to PATH, or set TESSERACT_CMD to the full "
                           "path of tesseract.exe.") from e
    _checked = True


def fix_ocr_text(text: str) -> str:
    for pattern, repl in FIXES:
        text = pattern.sub(repl, text)
    return text


def _gray(img: np.ndarray) -> np.ndarray:
    if img.ndim == 2:
        return img
    return cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY if img.shape[2] == 4 else cv2.COLOR_BGR2GRAY)


# ------------------------------------------------------------------------------------------------------------
# Preprocessing and grid lines
# ------------------------------------------------------------------------------------------------------------
def _line_length(img: np.ndarray) -> int:
    """Shortest stroke counted as a 'line': about 1/60 of the short side (38 px for A3 at 200 DPI)."""
    return max(25, min(img.shape[:2]) // 60)


def _line_masks(binary: np.ndarray, h_len: int, v_len: int):
    """White-on-black masks of long horizontal and vertical lines in a black-text-on-white binary image."""
    ink = 255 - binary
    h_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (h_len, 1)))
    v_mask = cv2.morphologyEx(ink, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, v_len)))
    return h_mask, v_mask


def _erase(binary: np.ndarray, h_mask: np.ndarray, v_mask: np.ndarray) -> np.ndarray:
    lines = cv2.dilate(h_mask | v_mask, np.ones((3, 3), np.uint8))   # also catch the soft edges of the lines
    clean = binary.copy()
    clean[lines > 0] = 255
    return clean


def preprocess(img: np.ndarray):
    """Return (clean binary image without long lines, horizontal-line mask, vertical-line mask).

    No median blur: measured on the sample scan it erased decimal points and thin strokes ("2.1" -> "21") and
    cost 12 of 124 words. Otsu alone already turns the light scanner noise white.
    """
    gray = _gray(img)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    n = _line_length(img)
    h_mask, v_mask = _line_masks(binary, n, n)
    return _erase(binary, h_mask, v_mask), h_mask, v_mask


def _merge(lines, tol=3):
    """Merge collinear pieces [pos, start, end] that touch or overlap (lines broken by noise)."""
    merged = []
    for pos, a, b in sorted(lines):
        last = merged[-1] if merged else None
        if last and abs(pos - last[0]) <= tol and a <= last[2] + tol:
            last[2] = max(last[2], b)
        else:
            merged.append([pos, a, b])
    return merged


def grid_lines_from_masks(h_mask: np.ndarray, v_mask: np.ndarray) -> dict:
    """Line masks -> {"h": [[x0, y, x1]], "v": [[x, y0, y1]]} in pixels (same format as vector rulings)."""
    h, v = [], []
    for mask, out, horizontal in ((h_mask, h, True), (v_mask, v, False)):
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for x, y, w, hh, _area in stats[1:].tolist():   # row 0 is the background; tolist() -> plain ints for JSON
            if horizontal:
                out.append([y + hh / 2, x, x + w])
            else:
                out.append([x + w / 2, y, y + hh])
    return {
        "h": [[round(a, 1), round(pos, 1), round(b, 1)] for pos, a, b in _merge(h)],
        "v": [[round(pos, 1), round(a, 1), round(b, 1)] for pos, a, b in _merge(v)],
    }


def detect_grid_lines(img: np.ndarray) -> dict:
    _, h_mask, v_mask = preprocess(img)
    return grid_lines_from_masks(h_mask, v_mask)


# ------------------------------------------------------------------------------------------------------------
# Tiled OCR
# ------------------------------------------------------------------------------------------------------------
def _tiles_1d(length: int, tile: int, overlap: int):
    """Tile start positions along one axis, and each tile's core [lo, hi).

    The boundary between two neighbouring tiles is the middle of their overlap, so cores neither overlap nor
    leave gaps, even when the last tile is shifted back to end exactly at the image edge.
    """
    if length <= tile:
        return [(0, 0, length)]
    starts = list(range(0, length - tile, tile - overlap))
    if starts[-1] + tile < length:
        starts.append(length - tile)
    cuts = [0] + [(starts[i] + starts[i - 1] + tile) / 2 for i in range(1, len(starts))] + [length]
    return [(s, cuts[i], cuts[i + 1]) for i, s in enumerate(starts)]


def _ocr_tiled(binary: np.ndarray) -> list[dict]:
    """OCR a binary image in overlapping tiles; return words in full-image pixel coordinates."""
    H, W = binary.shape[:2]
    tile, overlap = config.OCR_TILE_PX, config.OCR_TILE_OVERLAP
    words = []
    for ty, cy0, cy1 in _tiles_1d(H, tile, overlap):
        for tx, cx0, cx1 in _tiles_1d(W, tile, overlap):
            crop = binary[ty:ty + tile, tx:tx + tile]
            data = pytesseract.image_to_data(crop, config=PAGE_CONFIG, output_type=pytesseract.Output.DICT)
            for i, raw in enumerate(data["text"]):
                text = raw.strip()
                conf = float(data["conf"][i]) / 100.0
                if not text or conf < 0:
                    continue
                x0, y0 = tx + data["left"][i], ty + data["top"][i]
                x1, y1 = x0 + data["width"][i], y0 + data["height"][i]
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                if cx0 <= cx < cx1 and cy0 <= cy < cy1:     # only the tile that owns this spot keeps it
                    words.append({"text": text, "bbox": [x0, y0, x1, y1], "conf": conf})
    return words


def _keep(word: dict) -> bool:
    """Drop junk: very low confidence, or low-confidence specks with no letters/digits."""
    if word["conf"] < MIN_CONF:
        return False
    if not any(ch.isalnum() for ch in word["text"]) and word["conf"] < 0.6:
        return False
    return True


def _overlap_frac(a, b) -> float:
    """Fraction of box a covered by box b."""
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    area = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    return ix * iy / area


def _finish(word: dict, rot: int) -> dict:
    x0, y0, x1, y1 = word["bbox"]
    return {
        "text": fix_ocr_text(word["text"]),
        "bbox": [int(x0), int(y0), int(x1), int(y1)],
        "rot": rot,
        "conf": round(word["conf"], 3),
        "size": int((x1 - x0) if rot in (90, 270) else (y1 - y0)),   # text height across the reading direction
    }


def ocr_image(img: np.ndarray) -> list[dict]:
    """All words in an image: normal pass + rotated pass, de-duplicated, cleaned up."""
    _ensure_tesseract()
    clean, _, _ = preprocess(img)
    H = clean.shape[0]

    horizontal = [w for w in _ocr_tiled(clean) if _keep(w)]

    # Rotated pass: rotate clockwise so bottom-to-top text reads left-to-right, then map boxes back.
    # A point (x, y) in the original is at (H - 1 - y, x) in the rotated image.
    vertical = []
    for w in _ocr_tiled(cv2.rotate(clean, cv2.ROTATE_90_CLOCKWISE)):
        xr0, yr0, xr1, yr1 = w["bbox"]
        box = [yr0, H - xr1, yr1, H - xr0]
        width, height = box[2] - box[0], box[3] - box[1]
        if (len(w["text"]) >= 2 and height > 1.5 * width and width >= ROT_MIN_PX and w["conf"] >= ROT_MIN_CONF
                and _keep(w)):
            vertical.append({**w, "bbox": box})

    horizontal = [w for w in horizontal if not any(_overlap_frac(w["bbox"], v["bbox"]) > 0.3 for v in vertical)]
    return [_finish(w, 0) for w in horizontal] + [_finish(w, 90) for w in vertical]


# ------------------------------------------------------------------------------------------------------------
# Single cell
# ------------------------------------------------------------------------------------------------------------
def ocr_cell(png) -> dict:
    """Read one table cell (PNG bytes or an image array) as a single line of text -> {"text", "conf"}."""
    _ensure_tesseract()
    img = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_UNCHANGED) if isinstance(png, (bytes, bytearray)) \
        else png
    gray = cv2.resize(_gray(img), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    # After the 2x upscale a decimal point is ~6 px but a speck of scanner dust only ~2 px, so a 3x3 median now
    # removes the dust (which Tesseract reads as "." or ";") without eating the decimal point.
    gray = cv2.medianBlur(gray, 3)
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    # Erase cell borders: only lines almost as long as the cell itself, so letters are untouched.
    h_mask, v_mask = _line_masks(binary, max(3, int(binary.shape[1] * 0.8)), max(3, int(binary.shape[0] * 0.8)))
    binary = cv2.copyMakeBorder(_erase(binary, h_mask, v_mask), 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)

    data = pytesseract.image_to_data(binary, config=CELL_CONFIG, output_type=pytesseract.Output.DICT)
    parts = [(t.strip(), float(c)) for t, c in zip(data["text"], data["conf"]) if t.strip() and float(c) >= 0]
    if not parts:
        return {"text": "", "conf": 0.0}
    return {"text": fix_ocr_text(" ".join(t for t, _ in parts)),
            "conf": round(sum(c for _, c in parts) / len(parts) / 100.0, 3)}
