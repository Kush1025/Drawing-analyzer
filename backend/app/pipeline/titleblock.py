"""Title-block parser: find part number, revision, material, scale, units, author, date (+ title, sheet).

Input is the per-sheet JSON from ingest (segments = phrases with boxes, words = single words). Works the same for
vector text and OCR text; all positions are in the sheet's native units with a top-left origin.

How it works
------------
1. Labels. Every field has a list of labels it may appear under (``LABELS``). Text is compared after upper-casing
   and trimming a trailing "." or ":". Exact match first, then fuzzy (difflib similarity >= 0.8), so OCR typos such
   as "ORAWN BY" still count as "DRAWN BY".
2. Label -> value pairs, two layouts:
   - Inline "LABEL: value", possibly several in one phrase ("REV: A SCALE: 1:2"). We walk the words: a word that
     ends in ":" closes a label (a colon inside "1:2" does not), the 1-3 words before it are the label, and the
     words up to the next label are the value.
   - Boxed cells: a phrase that is just a label. Its value is the nearest phrase that is not itself a label, either
     on the same line to the right or just below it (a small label in the corner of a cell, the value underneath).
3. Duplicates. MATERIAL and PART NO. are also BOM column headers, and multi-sheet drawings repeat the title block.
   Each candidate is scored by how close it is to the other title-block labels on its sheet (the "cluster"), with
   a nudge towards the bottom-right corner (where title blocks live) and towards sheet 0. Lowest score wins.
   ``exclude_boxes`` lets the BOM parser hide its header cells completely.
4. Confidence. Each value is checked against the format its field should have (a date, "1:2", "MM", ...):
   0.95 if valid, 0.55 if not, multiplied by the OCR confidence (1.0 for vector text). Values are never
   "repaired": a wrong-looking value is kept as read and simply gets a low score.
5. ``needs_ai(fields)`` lists required fields that are missing or below 0.7. Only those go to the optional LLM step.

Try it:  python -m app.pipeline.titleblock ../samples/bracket_revA.pdf ../samples/floorplan_revA.svg
"""
import difflib
import math
import re
import sys
from datetime import datetime

from app.pipeline.textutils import normalize_bbox, union_bbox

LABELS = {
    "part_number": ["PART NO", "PART NUMBER", "P/N", "DWG NO", "DRAWING NO", "DRAWING NUMBER", "DOC NO"],
    "revision": ["REV", "REVISION", "ISSUE"],
    "material": ["MATERIAL", "MATL"],
    "scale": ["SCALE"],
    "units": ["UNITS", "UNIT"],
    "author": ["DRAWN BY", "DRAWN", "AUTHOR", "DRN"],
    "date": ["DATE"],
    "title": ["TITLE", "DRAWING TITLE"],
    "sheet": ["SHEET", "SHT"],
}
REQUIRED = ["part_number", "revision", "material", "scale", "units", "author", "date"]
FUZZY_MIN = 0.8
AI_THRESHOLD = 0.7
CONF_VALID, CONF_INVALID = 0.95, 0.55


def _norm(text: str) -> str:
    text = re.sub(r"\s+", " ", text.upper()).strip()
    return re.sub(r"[.:]+$", "", text).strip()


_LABEL_TO_FIELD = {_norm(label): field for field, labels in LABELS.items() for label in labels}


def match_label(text: str, fuzzy: bool = True):
    """Text -> (field, score) if it is a known label, else None. Exact match scores 1.0, fuzzy its similarity."""
    t = _norm(text)
    if not t:
        return None
    if t in _LABEL_TO_FIELD:
        return _LABEL_TO_FIELD[t], 1.0
    if not fuzzy:
        return None
    score, field = max((difflib.SequenceMatcher(None, t, label).ratio(), field)
                       for label, field in _LABEL_TO_FIELD.items())
    return (field, round(score, 3)) if score >= FUZZY_MIN else None


# ------------------------------------------------------------------------------------------------------------
# Format validation
# ------------------------------------------------------------------------------------------------------------
DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y", "%d-%b-%Y", "%d %b %Y"]
UNITS = {"MM", "CM", "M", "IN", "INCH", "INCHES", "METRIC", "IMPERIAL"}


def _valid_date(v: str) -> bool:
    for fmt in DATE_FORMATS:
        try:
            datetime.strptime(v.title() if "%b" in fmt else v, fmt)
            return True
        except ValueError:
            pass
    return False


VALIDATORS = {
    "revision": lambda v: bool(re.fullmatch(r"[A-Z]{1,2}|\d{1,3}|[A-Z]\d{1,2}", v.upper())),
    "scale": lambda v: bool(re.fullmatch(r"\d+(\.\d+)?\s*:\s*\d+(\.\d+)?|NTS|FULL", v.upper())),
    "units": lambda v: v.upper() in UNITS,
    "date": _valid_date,
    "part_number": lambda v: bool(re.fullmatch(r"[A-Z0-9][A-Z0-9\-_./]{2,}", v.upper())) and any(c.isdigit() for c in v),
    "sheet": lambda v: bool(re.fullmatch(r"\d+\s*(OF|/)\s*\d+", v.upper())),
}


def is_valid(field: str, value: str) -> bool:
    if not value:
        return False
    check = VALIDATORS.get(field)
    return check(value) if check else any(c.isalpha() for c in value)


# ------------------------------------------------------------------------------------------------------------
# Finding label -> value candidates
# ------------------------------------------------------------------------------------------------------------
def _centre(b):
    return (b[0] + b[2]) / 2, (b[1] + b[3]) / 2


def _inside(box, region) -> bool:
    cx, cy = _centre(box)
    return region[0] <= cx <= region[2] and region[1] <= cy <= region[3]


def _inline_labels(words):
    """Find "LABEL:" runs in a list of word dicts -> [(start, end, field, score)], end = index of the colon word."""
    found = []
    for k, w in enumerate(words):
        t = w["text"]
        if not (t.endswith(":") and (len(t) > 1 or k > 0)):
            continue
        first_allowed = found[-1][1] + 1 if found else 0
        end = k if len(t) > 1 else k - 1          # a lone ":" word closes the label before it
        hit = None
        for fuzzy in (False, True):               # all exact lengths first, so "A SCALE" can't fuzzy-match SCALE
            for n in (3, 2, 1):
                start = end - n + 1
                if start < first_allowed:
                    continue
                m = match_label(" ".join(x["text"] for x in words[start:end + 1]), fuzzy=fuzzy)
                if m:
                    hit = (start, k, m[0], m[1])
                    break
            if hit:
                break
        if hit:
            found.append(hit)
    return found


def _candidates(sheet, exclude):
    """All (field, label, value) candidates on one sheet."""
    words, segs = sheet["words"], sheet["segments"]
    cands, label_segs, standalone = [], set(), []

    for si, seg in enumerate(segs):
        if _excluded(seg["bbox"], exclude):
            continue
        ws = [words[i] for i in seg["words"]]
        inline = _inline_labels(ws)
        if inline:
            label_segs.add(si)
            for j, (start, end, field, score) in enumerate(inline):
                stop = inline[j + 1][0] if j + 1 < len(inline) else len(ws)
                label_box = union_bbox(w["bbox"] for w in ws[start:end + 1])
                value_ws = ws[end + 1:stop]
                if value_ws:
                    cands.append(_cand(sheet, field, score, label_box, value_ws))
                else:
                    standalone.append((field, score, label_box, seg))
            continue
        m = match_label(seg["text"])
        if m:
            label_segs.add(si)
            standalone.append((m[0], m[1], seg["bbox"], seg))

    for field, score, label_box, label_seg in standalone:
        value = _value_near(label_box, label_seg, segs, label_segs, exclude)
        cands.append(_cand(sheet, field, score, label_box, [value] if value else []))
    return cands


def _excluded(box, exclude) -> bool:
    return any(_inside(box, region) for region in exclude)


def _value_near(lb, label_seg, segs, label_segs, exclude):
    """Nearest non-label phrase to the right of (same line) or just below a stand-alone label."""
    size = label_seg["size"]
    best, best_gap = None, math.inf
    for si, s in enumerate(segs):
        if si in label_segs or s["rot"] != label_seg["rot"] or _excluded(s["bbox"], exclude):
            continue
        b = s["bbox"]
        same_line = abs(_centre(b)[1] - _centre(lb)[1]) <= 0.6 * max(size, s["size"])
        if same_line and b[0] >= lb[2] - 1 and b[0] - lb[2] <= 10 * size:
            gap = b[0] - lb[2]
        elif (b[1] >= lb[3] - 1 and b[1] - lb[3] <= max(4 * size, 1.5 * s["size"])
              and b[0] < lb[2] + 2 * size and b[2] > lb[0] - 2 * size):
            gap = b[1] - lb[3]
        else:
            continue
        if gap < best_gap:
            best, best_gap = s, gap
    return best


def _cand(sheet, field, score, label_box, value_parts):
    """Build one candidate. value_parts is a list of words or a list with one segment (both have text/bbox/conf)."""
    value = " ".join(p["text"] for p in value_parts).strip()
    return {
        "field": field,
        "match": score,
        "sheet_index": sheet["index"],
        "label_bbox": [round(v, 2) for v in label_box],
        "value": value,
        "bbox": [round(v, 2) for v in union_bbox(p["bbox"] for p in value_parts)] if value_parts else None,
        "value_conf": min((p["conf"] for p in value_parts), default=0.0),
        "source": sheet["text_source"],
        "_w": sheet["width"],
        "_h": sheet["height"],
    }


# ------------------------------------------------------------------------------------------------------------
# Picking the best candidate per field
# ------------------------------------------------------------------------------------------------------------
def _norm_centre(c):
    return _centre(normalize_bbox(c["label_bbox"], c["_w"], c["_h"]))


def _score(c, cands) -> float:
    """Lower is better: near the other fields' labels on this sheet, near the bottom-right, on sheet 0, has a value."""
    x, y = _norm_centre(c)
    others = [_norm_centre(o) for o in cands if o["sheet_index"] == c["sheet_index"] and o["field"] != c["field"]]
    if others:
        mx, my = sum(p[0] for p in others) / len(others), sum(p[1] for p in others) / len(others)
        cluster = math.hypot(x - mx, y - my)
    else:
        cluster = 0.5
    corner = math.hypot(1 - x, 1 - y)
    return (cluster + 0.3 * corner + (0.2 if c["sheet_index"] else 0.0)
            + (0.5 if not c["value"] else 0.0) + 0.5 * (1 - c["match"]))


def extract_title_block(sheets, exclude_boxes=()) -> dict:
    """sheets: sheet dicts from ingest. exclude_boxes: [(sheet_index, bbox), ...] in native units, to ignore."""
    cands = []
    for sheet in sheets:
        exclude = [b for si, b in exclude_boxes if si == sheet["index"]]
        cands += _candidates(sheet, exclude)

    fields = {}
    for field in LABELS:
        mine = [c for c in cands if c["field"] == field]
        if not mine:
            continue
        best = min(mine, key=lambda c: _score(c, cands))
        if not best["value"]:
            continue
        valid = is_valid(field, best["value"])
        fields[field] = {
            "value": best["value"],
            "sheet_index": best["sheet_index"],
            "bbox": best["bbox"],
            "label_bbox": best["label_bbox"],
            "confidence": round((CONF_VALID if valid else CONF_INVALID) * best["value_conf"], 3),
            "valid": valid,
            "source": best["source"],
        }
    return fields


def needs_ai(fields: dict) -> list[str]:
    """Required fields that are missing or below the confidence threshold."""
    return [f for f in REQUIRED if f not in fields or fields[f]["confidence"] < AI_THRESHOLD]


# ------------------------------------------------------------------------------------------------------------
# Quick look from the command line
# ------------------------------------------------------------------------------------------------------------
def _main(paths) -> None:
    from pathlib import Path
    from app.pipeline.ingest import ingest, load_sheet

    sys.stdout.reconfigure(encoding="utf-8")
    for p in paths:
        doc_id = f"tb_{Path(p).stem}"
        summary = ingest(p, doc_id)
        sheets = [load_sheet(doc_id, s["index"]) for s in summary["sheets"]]
        fields = extract_title_block(sheets)
        print(f"\n{Path(p).name}")
        print(f"  {'field':<12} {'value':<22} {'conf':>5}  sheet  source")
        for f in LABELS:
            if f in fields:
                r = fields[f]
                print(f"  {f:<12} {r['value']:<22} {r['confidence']:>5.2f}  {r['sheet_index']:>5}  {r['source']}")
            else:
                print(f"  {f:<12} {'(not found)':<22}")
        print(f"  needs_ai: {needs_ai(fields)}")


if __name__ == "__main__":
    _main(sys.argv[1:])
