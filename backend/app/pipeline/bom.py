"""BOM parser: find bill-of-materials tables and turn them into rows with hierarchy.

Input is the per-sheet JSON from ingest (words, segments, ruling lines). Works for vector text and OCR text; on OCR
sheets it re-reads single cells from the original file to recover what sparse OCR missed.

How it works
------------
1. Header row: a line of text with at least 3 known column names (ITEM, PART NO., DESCRIPTION, QTY, MATERIAL and
   synonyms, fuzzy-matched for OCR typos), one of which is QTY or ITEM.
2. Columns: vertical ruling lines that cross the header row are the column borders. A header with no ruling to its
   left gets "its left edge minus a small margin" instead. A space between two rulings with no recognised header
   becomes an ``extra_N`` column. If there is no QTY column, an extra column of mostly small whole numbers becomes QTY.
3. Rows: walk away from the header (down, or up when the BOM is stacked above a title block, header at the bottom).
   Each word goes into the column that contains its centre. For every line of text:
   - on OCR sheets the item-number cell is re-read with ``ocr_cell`` first (lone digits are what sparse OCR misses);
   - an item number like 2, 2.1, 1.2.3 or D1 starts a new row;
   - an empty item cell with 2+ other filled cells is still a row (low confidence, needs review);
   - only a description filled in -> a wrapped line, appended to the previous row's description;
   - stop only when the line clearly is not a BOM row: non-item text in the item column (e.g. the title block's
     "TITLE" label), a title-block label, another header, or a big gap.
4. On OCR sheets the quantity cells, empty cells and cells below 0.7 OCR confidence are also re-read with
   ``ocr_cell``; a re-read replaces a low-confidence cell only if it is more confident.
5. Hierarchy from the numbering: "2.1" has parent "2" and level 1.

Each row keeps ``sheet_index``, ``bbox`` (native units), ``confidence``, ``source`` and its raw ``cells``. The result also
lists the header cell boxes (the title-block parser can exclude them) and the table boxes (the callout parser skips
them).

Try it:  python -m app.pipeline.bom ../samples/bracket_revA.pdf ../samples/floorplan_revA.svg
"""
import difflib
import math
import re
import statistics
import sys

from app.pipeline.textutils import normalize_bbox, union_bbox
from app.pipeline.titleblock import match_label

COLUMNS = {
    "item_no": ["ITEM", "ITEM NO", "NO", "POS", "FIND NO"],
    "part_number": ["PART NO", "PART NUMBER", "P/N"],
    "name": ["DESCRIPTION", "DESC", "NAME", "PART NAME"],
    "qty": ["QTY", "QUANTITY"],
    "material": ["MATERIAL", "MATL"],
}
ITEM_RE = re.compile(r"[A-Z]{0,3}\d{1,4}(\.\d{1,3})*[A-Z]?")
QTY_RE = re.compile(r"\d+([.,]\d+)?")
FUZZY_MIN = 0.8
CELL_MIN_CONF = 0.5        # an ocr_cell reading must be at least this sure to replace the original
REVIEW_BELOW = 0.7
GAP_STOP = 2.5             # stop when a line is more than this many row pitches from the previous one


def _norm(text: str) -> str:
    text = re.sub(r"\s+", " ", text.upper()).strip()
    return re.sub(r"[.:]+$", "", text).strip()


_NAME_TO_COL = {_norm(n): col for col, names in COLUMNS.items() for n in names}


def match_column(text: str):
    """Header text -> column key (exact match first, then fuzzy), else None."""
    t = _norm(text)
    if not t:
        return None
    if t in _NAME_TO_COL:
        return _NAME_TO_COL[t]
    if len(t) < 4:          # too short to fuzzy-match safely ("NO" vs "N0" etc.)
        return None
    score, col = max((difflib.SequenceMatcher(None, t, n).ratio(), c) for n, c in _NAME_TO_COL.items())
    return col if score >= FUZZY_MIN else None


def is_item(text: str) -> bool:
    return bool(ITEM_RE.fullmatch(text.upper()))


def parse_qty(text: str):
    """'6' -> 6, '2.5' -> 2.5, anything else -> None."""
    t = text.strip()
    if not QTY_RE.fullmatch(t):
        return None
    v = float(t.replace(",", "."))
    return int(v) if v.is_integer() else v


# ------------------------------------------------------------------------------------------------------------
# Geometry helpers
# ------------------------------------------------------------------------------------------------------------
def _cy(b):
    return (b[1] + b[3]) / 2


def _cx(b):
    return (b[0] + b[2]) / 2


def _lines_of(items):
    """Group items (words or segments, horizontal text) into lines by vertical centre."""
    lines = []
    for it in sorted(items, key=lambda i: _cy(i["bbox"])):
        if lines and abs(_cy(it["bbox"]) - lines[-1]["cy"]) <= 0.5 * max(it["size"], lines[-1]["size"]):
            ln = lines[-1]
            ln["items"].append(it)
            ln["cy"] = statistics.mean(_cy(i["bbox"]) for i in ln["items"])
            ln["size"] = max(ln["size"], it["size"])
        else:
            lines.append({"items": [it], "cy": _cy(it["bbox"]), "size": it["size"]})
    for ln in lines:
        ln["y0"] = min(i["bbox"][1] for i in ln["items"])
        ln["y1"] = max(i["bbox"][3] for i in ln["items"])
    return lines


# ------------------------------------------------------------------------------------------------------------
# 1 + 2: header and columns
# ------------------------------------------------------------------------------------------------------------
def _header_parts(seg, words):
    """Column names inside one phrase. Narrow columns can glue two names into one phrase ("ITEM PART NO"), so the
    phrase's words are matched greedily, longest name first."""
    ws = [words[i] for i in seg["words"]] or [seg]
    parts, i = [], 0
    while i < len(ws):
        for n in (3, 2, 1):
            chunk = ws[i:i + n]
            if len(chunk) == n and (col := match_column(" ".join(w["text"] for w in chunk))):
                parts.append((col, {"text": " ".join(w["text"] for w in chunk), "size": seg["size"],
                                    "bbox": union_bbox(w["bbox"] for w in chunk)}))
                i += n
                break
        else:
            i += 1
    return parts


def _find_headers(sheet):
    headers = []
    for ln in _lines_of([s for s in sheet["segments"] if s["rot"] == 0]):
        found = {}
        for seg in sorted(ln["items"], key=lambda s: s["bbox"][0]):
            for col, part in _header_parts(seg, sheet["words"]):
                if col not in found:
                    found[col] = part
        if len(found) >= 3 and ("qty" in found or "item_no" in found):
            headers.append({"cols": found, "y0": ln["y0"], "y1": ln["y1"], "cy": ln["cy"],
                            "size": statistics.median(s["size"] for s in found.values())})
    return headers


def _columns(header, sheet):
    """Column intervals [(name, x0, x1)] for one header row, using ruling lines where they exist."""
    heads = sorted(header["cols"].items(), key=lambda kv: kv[1]["bbox"][0])
    size, margin = header["size"], header["size"] * 0.5
    reach = 3 * size
    crossing = [v for v in sheet["rulings"]["v"] if v[1] <= header["cy"] <= v[2]]

    def table_edge(v):  # a table rule starts or ends near the header row; a page border spans far beyond it
        return v[1] >= header["y0"] - reach or v[2] <= header["y1"] + reach

    first, last = heads[0][1]["bbox"], heads[-1][1]["bbox"]
    left_win, right_win = first[0] - 4 * size, last[2] + 25 * size
    xs = sorted(v[0] for v in crossing)

    lefts = []
    prev_x1 = left_win
    for name, seg in heads:
        b = seg["bbox"]
        between = [x for x in xs if prev_x1 < x <= b[0] + 1]
        lefts.append(max(between) if between else b[0] - margin)
        prev_x1 = b[2]

    right_candidates = [x for x in xs if last[2] <= x <= right_win]
    right = min(right_candidates) if right_candidates else math.inf
    if right_candidates:                           # further table rules (extra columns after the last header)
        for v in sorted(crossing, key=lambda v: v[0]):
            if v[0] > right and table_edge(v):
                right = v[0]

    inner = [x for x in xs if lefts[0] < x < right and not any(s["bbox"][0] <= x <= s["bbox"][2] for _, s in heads)]
    bounds = sorted(set(lefts + inner))
    bounds = [x for i, x in enumerate(bounds) if i == 0 or x - bounds[i - 1] > 1] + [right]

    cols, extra = [], 0
    for x0, x1 in zip(bounds, bounds[1:]):
        name = next((n for n, s in heads if x0 <= _cx(s["bbox"]) < x1), None)
        if name is None:
            extra += 1
            name = f"extra_{extra}"
        cols.append((name, x0, x1))
    return cols


# ------------------------------------------------------------------------------------------------------------
# 3: walking the rows
# ------------------------------------------------------------------------------------------------------------
def _row_extent(line, sheet, x0, x1):
    """Top and bottom of a table row: the nearest horizontal rules around its text, else the text +- a margin."""
    hs = [h for h in sheet["rulings"]["h"] if h[0] <= x0 + 2 and h[2] >= min(x1, sheet["width"]) - 2]
    above = [h[1] for h in hs if h[1] <= line["y0"] + 1 and line["y0"] - h[1] < 2 * line["size"]]
    below = [h[1] for h in hs if h[1] >= line["y1"] - 1 and h[1] - line["y1"] < 2 * line["size"]]
    pad = 0.4 * line["size"]
    return (max(above) if above else line["y0"] - pad), (min(below) if below else line["y1"] + pad)


class _CellReader:
    """Re-reads single cells of an OCR sheet from the original file (no-op for vector sheets)."""

    def __init__(self, sheet, source_path):
        self.sheet = sheet
        self.on = sheet["text_source"] == "ocr" and source_path is not None
        self.path = source_path

    def read(self, box):
        if not self.on:
            return None
        from app.pipeline.ingest import crop_png
        from app.pipeline.ocr import ocr_cell
        w, h = self.sheet["width"], self.sheet["height"]
        inset_y = 0.12 * (box[3] - box[1])
        inset_x = min(inset_y, 0.1 * (box[2] - box[0]))
        b = [box[0] + inset_x, box[1] + inset_y, box[2] - inset_x, box[3] - inset_y]
        if b[2] - b[0] < 2 or b[3] - b[1] < 2:
            return None
        return ocr_cell(crop_png(self.path, self.sheet["index"], normalize_bbox(b, w, h)))


def _cells_of(line, cols):
    cells = {}
    for w in sorted(line["items"], key=lambda w: w["bbox"][0]):
        name = next((n for n, x0, x1 in cols if x0 <= _cx(w["bbox"]) < x1), None)
        if name:
            cells.setdefault(name, []).append(w)
    return {n: {"text": " ".join(w["text"] for w in ws), "conf": min(w["conf"] for w in ws),
                "bbox": union_bbox(w["bbox"] for w in ws)} for n, ws in cells.items()}


def _clearly_not_bom(cells):
    """A line that ends the table: a title-block label or another header row."""
    texts = [c["text"] for c in cells.values()]
    if any(match_label(t, fuzzy=False) for t in texts):
        return True
    return sum(1 for t in texts if match_column(t)) >= 2


def _walk(header, cols, sheet, reader):
    x0, x1 = cols[0][1], cols[-1][2]
    x1_eff = x1 if math.isfinite(x1) else sheet["width"]
    words = [w for w in sheet["words"] if w["rot"] == 0 and x0 <= _cx(w["bbox"]) < x1_eff
             and not header["y0"] - 1 <= _cy(w["bbox"]) <= header["y1"] + 1]
    lines = _lines_of(words)
    below = [ln for ln in lines if ln["cy"] > header["cy"]]
    above = sorted([ln for ln in lines if ln["cy"] < header["cy"]], key=lambda ln: -ln["cy"])
    near = 3 * max(header["size"], header["y1"] - header["y0"])
    if below and below[0]["y0"] - header["y1"] <= near:
        ordered, direction = below, "down"
    elif above and header["y0"] - above[0]["y1"] <= near:
        ordered, direction = above, "up"
    else:
        return [], {"direction": None, "skipped": []}

    has_item_col = any(n == "item_no" for n, _, _ in cols)
    rows, skipped, prev_cy, pitch = [], [], header["cy"], None
    for ln in ordered:
        gap = abs(ln["cy"] - prev_cy)
        if pitch is not None and gap > GAP_STOP * pitch:
            break
        cells = _cells_of(ln, cols)
        if not cells:
            continue
        if _clearly_not_bom(cells):
            break
        top, bottom = _row_extent(ln, sheet, x0, x1_eff)
        boxes = {n: [cx0, top, min(cx1, x1_eff), bottom] for n, cx0, cx1 in cols}

        if has_item_col:                                   # user's rule: re-read the item cell before deciding
            reread = reader.read(boxes["item_no"])
            if reread and is_item(reread["text"]) and reread["conf"] >= CELL_MIN_CONF:
                cells["item_no"] = {"text": reread["text"], "conf": reread["conf"], "bbox": boxes["item_no"],
                                    "reread": True}
        item = cells.get("item_no", {}).get("text", "")
        others = [n for n in cells if n != "item_no"]

        if item and not is_item(item):
            break                                          # e.g. the title block's "TITLE" label
        if item or len(others) >= 2:
            rows.append({"cells": cells, "boxes": boxes, "top": top, "bottom": bottom})
        elif others == ["name"] and rows:
            prev = rows[-1]["cells"]
            name = prev.setdefault("name", {"text": "", "conf": 1.0, "bbox": cells["name"]["bbox"]})
            name["text"] = (name["text"] + " " + cells["name"]["text"]).strip()
            name["conf"] = min(name["conf"], cells["name"]["conf"])
            rows[-1]["top"], rows[-1]["bottom"] = min(rows[-1]["top"], top), max(rows[-1]["bottom"], bottom)
        else:
            skipped.append(" | ".join(c["text"] for c in cells.values()))
            continue                                       # ambiguous line: not a row, but not the end either
        if pitch is None:
            pitch = gap
        prev_cy = ln["cy"]
    return rows, {"direction": direction, "skipped": skipped}


# ------------------------------------------------------------------------------------------------------------
# 4 + 5: finishing rows
# ------------------------------------------------------------------------------------------------------------
def _promote_qty(cols, raw_rows, reader=None):
    """No QTY header? An extra column whose cells are mostly small whole numbers becomes QTY.

    On scans the QTY header itself can be misread (one Tesseract build reads it differently), and sparse OCR
    misses most lone digits, so an unnamed column can look empty. Its empty cells are therefore re-read one by one
    before deciding.
    """
    if any(n == "qty" for n, _, _ in cols):
        return cols
    for name, _, _ in cols:
        if not name.startswith("extra_"):
            continue
        if reader is not None and reader.on:
            for r in raw_rows:
                if name in r["cells"]:
                    continue
                got = reader.read(r["boxes"][name])
                if got and got["conf"] >= CELL_MIN_CONF and parse_qty(got["text"]) is not None:
                    r["cells"][name] = {"text": got["text"], "conf": got["conf"], "bbox": r["boxes"][name],
                                        "reread": True}
        vals = [r["cells"][name]["text"] for r in raw_rows if name in r["cells"]]
        ints = [v for v in vals if re.fullmatch(r"\d{1,3}", v)]
        if vals and len(ints) >= 0.6 * len(vals):
            for r in raw_rows:
                if name in r["cells"]:
                    r["cells"]["qty"] = r["cells"].pop(name)
                r["boxes"]["qty"] = r["boxes"].pop(name)
            return [("qty" if n == name else n, a, b) for n, a, b in cols]
    return cols


def _finish(raw, cols, sheet, reader):
    cells, boxes = raw["cells"], raw["boxes"]
    if reader.on:                       # re-read qty cells, empty cells and cells OCR itself was unsure about
        for name, _, _ in cols:
            old = cells.get(name)
            if name == "item_no" or (name != "qty" and old and old["conf"] >= REVIEW_BELOW):
                continue
            got = reader.read(boxes[name])
            if not got or not got["text"] or got["conf"] < CELL_MIN_CONF:
                continue
            if name == "qty" and parse_qty(got["text"]) is None:
                continue
            if old and name != "qty" and got["conf"] <= old["conf"]:
                continue
            cells[name] = {"text": got["text"], "conf": got["conf"], "bbox": boxes[name], "reread": True}

    item = cells.get("item_no", {}).get("text") or None
    qty_text = cells.get("qty", {}).get("text", "")
    qty = parse_qty(qty_text) if qty_text else None
    conf = min((c["conf"] for c in cells.values()), default=0.0)
    if not item or not is_item(item) or ("qty" in boxes and qty is None):
        conf *= 0.6
    parent = item.rsplit(".", 1)[0] if item and "." in item else None
    right = min(cols[-1][2], sheet["width"])
    return {
        "item_no": item,
        "part_number": cells.get("part_number", {}).get("text") or None,
        "name": cells.get("name", {}).get("text") or None,
        "qty": qty,
        "material": cells.get("material", {}).get("text") or None,
        "parent_item_no": parent,
        "level": item.count(".") if item else 0,
        "sheet_index": sheet["index"],
        "bbox": [round(v, 2) for v in (cols[0][1], raw["top"], right, raw["bottom"])],
        "confidence": round(conf, 3),
        "needs_review": conf < REVIEW_BELOW,
        "source": sheet["text_source"],
        "cells": {n: c["text"] for n, c in cells.items()},
    }


def find_header_boxes(sheets) -> list:
    """Just the BOM header cells [(sheet_index, bbox)]: cheap (no row walk, no OCR), for the title-block step."""
    return [(sheet["index"], seg["bbox"]) for sheet in sheets for h in _find_headers(sheet) for seg in h["cols"].values()]


def extract_bom(sheets, source_path=None) -> dict:
    """Find every BOM table on every sheet. source_path (the original file) enables cell re-reads on OCR sheets."""
    rows, tables, header_boxes = [], [], []
    for sheet in sheets:
        reader = _CellReader(sheet, source_path)
        for header in _find_headers(sheet):
            cols = _columns(header, sheet)
            raw_rows, info = _walk(header, cols, sheet, reader)
            cols = _promote_qty(cols, raw_rows, reader)
            table_rows = [_finish(r, cols, sheet, reader) for r in raw_rows]
            rows += table_rows
            header_boxes += [(sheet["index"], seg["bbox"]) for seg in header["cols"].values()]
            right = min(cols[-1][2], sheet["width"])
            ys = [header["y0"], header["y1"]] + [v for r in raw_rows for v in (r["top"], r["bottom"])]
            tables.append({"sheet_index": sheet["index"], "bbox": [round(cols[0][1], 2), round(min(ys), 2),
                                                                     round(right, 2), round(max(ys), 2)],
                           "columns": [n for n, _, _ in cols], "rows": len(table_rows), **info})
    return {"rows": rows, "tables": tables, "header_boxes": header_boxes}


# ------------------------------------------------------------------------------------------------------------
# Quick look from the command line
# ------------------------------------------------------------------------------------------------------------
def _main(paths) -> None:
    from pathlib import Path
    from app.pipeline.ingest import ingest, load_sheet

    sys.stdout.reconfigure(encoding="utf-8")
    for p in paths:
        doc_id = f"bom_{Path(p).stem}"
        summary = ingest(p, doc_id)
        sheets = [load_sheet(doc_id, s["index"]) for s in summary["sheets"]]
        result = extract_bom(sheets, source_path=p)
        print(f"\n{Path(p).name}")
        for t in result["tables"]:
            print(f"  table on sheet {t['sheet_index']}: {t['rows']} rows, direction {t['direction']}, "
                  f"columns {t['columns']}" + (f", skipped lines {t['skipped']}" if t["skipped"] else ""))
        print(f"  {'item':<5} {'part no':<9} {'name':<25} {'qty':>4}  {'material':<12} {'parent':<6} lvl  conf  src")
        for r in result["rows"]:
            print(f"  {r['item_no'] or '?':<5} {r['part_number'] or '':<9} {r['name'] or '':<25} "
                  f"{'' if r['qty'] is None else r['qty']:>4}  {r['material'] or '':<12} {r['parent_item_no'] or '':<6} "
                  f"{r['level']:>3}  {r['confidence']:.2f}  {r['source']}" + ("  REVIEW" if r["needs_review"] else ""))


if __name__ == "__main__":
    _main(sys.argv[1:])
