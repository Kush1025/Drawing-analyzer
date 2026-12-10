"""Callouts: dimensions, tolerances, fits, GD&T, threads, surface finish and notes, with their numbers parsed.

Input is the per-sheet JSON from ingest (segments = phrases with boxes, vector or OCR). Every phrase outside the
excluded areas (BOM tables, title blocks) is run through a list of regular-expression classifiers. The first one that
matches decides the kind and pulls out the numbers.

Order matters, most specific first:
  gdt        "FLATNESS 0.05", or a stitched frame "POS | Ø0.20 M | A | B"
  note       "3. HOLE POSITIONS ARE CRITICAL."           (the bare "NOTES:" heading is skipped)
  thread     "M6X1.0 - 6H THRU", "1/4-20 UNC"            nominal = major diameter
  fit        "4X Ø12.00 H7"                              nominal 12, fit H7
  bilateral  "THICKNESS 6.35 +0.05/-0.00"                nominal 6.35, +0.05 / -0.00
  angle      "45°", "30° ±0.5°"
  tolerance  "120.00 ±0.10", "SLOT 25.00 X 10.00 ±0.05"  nominal = first number, ± the tolerance
  surface    "Ra 1.6"
  dimension  "R5.00 TYP", "2X C2.00 CHAMFER", "Ø24.00", "12.50"

GD&T frames are drawn as separate boxed cells, so ingest sees "POS", "Ø0.20 M", "A", "B" as separate phrases. Before
classifying, a GD&T characteristic is joined with the frame-cell-looking phrases directly to its right on the same
line. A characteristic only counts if it stands alone or is followed by a number, so "FLAT WASHER" is not GD&T.

OCR often reads "±" as "+". A single "+x" after a number, with no "-y" anywhere, is therefore treated as ± but with a
lower confidence, so a human can confirm it.

A bare whole number ("4") is not a dimension: it needs a decimal point, a prefix (R, Ø, C, nX) or a word like TYP.
That keeps OCR noise and stray table digits out.

Critical: fits, GD&T, and notes that contain CRITICAL or CTQ.

Try it:  python -m app.pipeline.callouts ../samples/bracket_revA.pdf
"""
import re
import statistics
import sys

from app.pipeline.textutils import union_bbox
from app.pipeline.titleblock import extract_title_block

BASE_CONF = 0.95
OCR_PLUS_FACTOR = 0.6       # "120.00 +0.10" read from a scan: probably ±, but not sure

NUM = r"(?:\d+(?:[.,]\d+)?|[.,]\d+)"
GDT_CHARS = ["TOTAL RUNOUT", "POSITION", "POS", "TP", "FLATNESS", "STRAIGHTNESS", "CIRCULARITY", "ROUNDNESS",
             "CYLINDRICITY", "PERPENDICULARITY", "PERP", "PARALLELISM", "ANGULARITY", "PROFILE", "RUNOUT",
             "CONCENTRICITY", "SYMMETRY"]
GDT_SYMBOLS = "⌖⏥⟂∥∠⌓⌒○◎⌭↗⌰⏤"

RE_GDT = re.compile(rf"^(?:{'|'.join(GDT_CHARS)}|[{GDT_SYMBOLS}])(?:\s*$|\s*[|]|\s+[Ø⌀]?\s*{NUM})")
RE_GDT_START = re.compile(rf"^(?:{'|'.join(GDT_CHARS)}|[{GDT_SYMBOLS}])$")
RE_CELL = re.compile(rf"^(?:[Ø⌀]?\s*{NUM}(?:\s*[MLPSF])?|[A-Z](?:\s*[MLP])?(?:\s*-\s*[A-Z])?)$")
RE_NOTES_HEADING = re.compile(r"^(GENERAL\s+)?NOTES?\s*:?$")
RE_NOTE = re.compile(r"^(\d{1,2})[.)]\s+\S")
RE_THREAD_M = re.compile(rf"^(?:\d+X\s*)?M(?P<d>{NUM})(?:\s*X\s*(?P<p>{NUM}))?(?:\s|-|$)")
RE_THREAD_UN = re.compile(r"^(?:\d+X\s*)?(?P<d>\d+/\d+|#?\d+|\d*\.\d+)\s*-\s*(?P<tpi>\d+)\s*(?:UNC|UNF|UNEF|UN)\b")
RE_FIT = re.compile(rf"^(?:\d+X\s*)?(?:[Ø⌀]\s*)?(?P<nom>{NUM})\s*(?P<fit>[A-Z]{{1,2}}\d{{1,2}})(?:/[A-Z]{{1,2}}\d{{1,2}})?"
                    rf"(?:\s+\S.*)?$", re.IGNORECASE)
RE_BILATERAL = re.compile(rf"(?P<nom>{NUM})\s*\+\s*(?P<p>{NUM})\s*/?\s*-\s*(?P<m>{NUM})")
RE_PLUSMINUS = re.compile(rf"(?:±|\+/-|\+-)\s*(?P<t>{NUM})")
RE_OCR_PLUS = re.compile(rf"(?P<nom>{NUM})\s+\+\s*(?P<t>{NUM})\s*$")
RE_ANGLE = re.compile(rf"(?P<nom>{NUM})\s*°")
RE_SURFACE = re.compile(rf"\bR[AZ]\s*(?P<v>{NUM})\b")
RE_DIM = re.compile(rf"^(?P<count>\d+X\s*)?(?P<pre>SR|SØ|R|Ø|⌀|C)?\s*(?P<nom>{NUM})(?P<rest>(?:\s+[A-Z][A-Z.]*)*)$")
RE_COUNT = re.compile(r"^\d+X\s*")


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def _cy(b):
    return (b[1] + b[3]) / 2


def _cx(b):
    return (b[0] + b[2]) / 2


# ------------------------------------------------------------------------------------------------------------
# Classification of one phrase
# ------------------------------------------------------------------------------------------------------------
def classify(text: str):
    """Text -> dict(kind, nominal, tol_plus, tol_minus, fit, critical, conf_factor) or None if not a callout."""
    t = re.sub(r"\s+", " ", text.strip())
    u = t.upper()
    if not u or RE_NOTES_HEADING.match(u):
        return None

    def out(kind, nominal=None, tol_plus=None, tol_minus=None, fit=None, critical=False, factor=1.0):
        return dict(kind=kind, nominal=nominal, tol_plus=tol_plus, tol_minus=tol_minus, fit=fit,
                    critical=critical, conf_factor=factor)

    if RE_GDT.match(u):
        m = re.search(NUM, u)
        return out("gdt", tol_plus=_num(m.group()) if m else None, critical=True)
    if RE_NOTE.match(u):
        return out("note", critical=bool(re.search(r"\b(CRITICAL|CTQ)\b", u)))
    if m := RE_THREAD_M.match(u):
        return out("thread", nominal=_num(m.group("d")))
    if m := RE_THREAD_UN.match(u):
        d = m.group("d").lstrip("#")
        nominal = int(d.split("/")[0]) / int(d.split("/")[1]) if "/" in d else _num(d)
        return out("thread", nominal=nominal)
    if m := RE_FIT.match(t):
        return out("fit", nominal=_num(m.group("nom")), fit=m.group("fit").upper(), critical=True)
    if m := RE_BILATERAL.search(u):
        minus = _num(m.group("m"))
        return out("bilateral", nominal=_num(m.group("nom")), tol_plus=_num(m.group("p")),
                   tol_minus=-minus if minus else 0.0)
    if m := RE_ANGLE.search(u):
        pm = RE_PLUSMINUS.search(u)
        tol = _num(pm.group("t")) if pm else None
        return out("angle", nominal=_num(m.group("nom")), tol_plus=tol, tol_minus=-tol if tol else None)
    if pm := RE_PLUSMINUS.search(u):
        before = RE_COUNT.sub("", u[:pm.start()])
        first = re.search(NUM, before)
        if first:
            tol = _num(pm.group("t"))
            return out("tolerance", nominal=_num(first.group()), tol_plus=tol, tol_minus=-tol)
    if (m := RE_OCR_PLUS.search(u)) and "-" not in u:
        tol = _num(m.group("t"))
        return out("tolerance", nominal=_num(m.group("nom")), tol_plus=tol, tol_minus=-tol, factor=OCR_PLUS_FACTOR)
    if m := RE_SURFACE.search(u):
        return out("surface_finish", nominal=_num(m.group("v")))
    if m := RE_DIM.match(u):
        if m.group("count") or m.group("pre") or "." in m.group("nom") or "," in m.group("nom") or m.group("rest"):
            return out("dimension", nominal=_num(m.group("nom")))
    return None


# ------------------------------------------------------------------------------------------------------------
# GD&T frame stitching
# ------------------------------------------------------------------------------------------------------------
def _clean_cell(text: str) -> str:
    return re.sub(r"(\d)\s*([MLPSF])$", r"\1 \2", text.strip())   # "Ø0.20M" -> "Ø0.20 M"


def _stitch_gdt(segs):
    """Join each GD&T characteristic with the frame cells to its right. Returns (stitched phrases, used indices)."""
    stitched, used = [], set()
    for i, s in enumerate(segs):
        if i in used or not RE_GDT_START.match(s["text"].strip().upper()):
            continue
        row = sorted((j for j, o in enumerate(segs) if j != i and j not in used and o["rot"] == s["rot"]
                      and abs(_cy(o["bbox"]) - _cy(s["bbox"])) <= 0.5 * max(o["size"], s["size"])
                      and o["bbox"][0] > s["bbox"][0]), key=lambda j: segs[j]["bbox"][0])
        cells, end = [i], s["bbox"][2]
        for j in row:
            o = segs[j]
            if o["bbox"][0] - end > 6 * max(o["size"], s["size"]) or not RE_CELL.match(o["text"].strip().upper()):
                break
            cells.append(j)
            end = o["bbox"][2]
        if len(cells) < 2:
            continue
        parts = [segs[j] for j in cells]
        stitched.append({**s, "text": " | ".join(_clean_cell(p["text"]) for p in parts),
                         "bbox": union_bbox(p["bbox"] for p in parts), "conf": min(p["conf"] for p in parts)})
        used.update(cells)
    return stitched, used


# ------------------------------------------------------------------------------------------------------------
# Public API
# ------------------------------------------------------------------------------------------------------------
def _excluded(box, regions) -> bool:
    cx, cy = _cx(box), _cy(box)
    return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in regions)


def default_excludes(sheets, bom_result=None) -> list:
    """Areas to skip: every BOM table, plus each sheet's title block (the area around its labels and values)."""
    regions = []
    bom_result = bom_result or {"tables": [], "header_boxes": []}
    for t in bom_result["tables"]:
        regions.append((t["sheet_index"], t["bbox"]))
    for sheet in sheets:
        hidden = [(si, b) for si, b in bom_result["header_boxes"] if si == sheet["index"]]
        fields = extract_title_block([sheet], exclude_boxes=hidden)
        boxes = [b for f in fields.values() for b in (f["bbox"], f["label_bbox"]) if b]
        if boxes:
            pad = statistics.median(s["size"] for s in sheet["segments"]) if sheet["segments"] else 0
            x0, y0, x1, y1 = union_bbox(boxes)
            regions.append((sheet["index"], [x0 - pad, y0 - pad, x1 + pad, y1 + pad]))
    return regions


def extract_callouts(sheets, exclude_boxes=()) -> list[dict]:
    """All callouts on all sheets, skipping phrases whose centre lies in an excluded (sheet_index, bbox) area."""
    results = []
    for sheet in sheets:
        regions = [b for si, b in exclude_boxes if si == sheet["index"]]
        segs = [s for s in sheet["segments"] if not _excluded(s["bbox"], regions)]
        stitched, used = _stitch_gdt(segs)
        for s in stitched + [s for i, s in enumerate(segs) if i not in used]:
            c = classify(s["text"])
            if not c:
                continue
            factor = c.pop("conf_factor")
            results.append({
                **c,
                "text": s["text"].strip(),
                "sheet_index": sheet["index"],
                "bbox": [round(v, 2) for v in s["bbox"]],
                "rot": s["rot"],
                "confidence": round(BASE_CONF * s["conf"] * factor, 3),
                "source": sheet["text_source"],
            })
    results.sort(key=lambda c: (c["sheet_index"], round(c["bbox"][1]), c["bbox"][0]))
    return results


# ------------------------------------------------------------------------------------------------------------
# Quick look from the command line
# ------------------------------------------------------------------------------------------------------------
def _fmt(v):
    return "" if v is None else f"{v:g}"


def _main(paths) -> None:
    from pathlib import Path
    from app.pipeline.bom import extract_bom
    from app.pipeline.ingest import ingest, load_sheet

    sys.stdout.reconfigure(encoding="utf-8")
    for p in paths:
        doc_id = f"co_{Path(p).stem}"
        summary = ingest(p, doc_id)
        sheets = [load_sheet(doc_id, s["index"]) for s in summary["sheets"]]
        bom = extract_bom(sheets, source_path=p)
        callouts = extract_callouts(sheets, default_excludes(sheets, bom))
        print(f"\n{Path(p).name}: {len(callouts)} callouts")
        print(f"  {'sh':<2} {'kind':<14} {'text':<52} {'nominal':>7} {'+tol':>6} {'-tol':>6}  crit  conf")
        for c in callouts:
            print(f"  {c['sheet_index']:<2} {c['kind']:<14} {c['text'][:52]:<52} {_fmt(c['nominal']):>7} "
                  f"{_fmt(c['tol_plus']):>6} {_fmt(c['tol_minus']):>6}  {'YES ' if c['critical'] else '    '}  "
                  f"{c['confidence']:.2f}" + (f"  rot {c['rot']}" if c["rot"] else ""))


if __name__ == "__main__":
    _main(sys.argv[1:])
