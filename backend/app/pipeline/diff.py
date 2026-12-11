"""Revision diff: what changed between Rev A and Rev B of a drawing (or a 3D mesh).

Everything here is a plain function on plain data (dicts, numpy arrays); the job runner (jobs.py) loads the inputs
and stores the result. Four kinds of comparison:

1. Metadata (the extracted, possibly human-corrected rows)
   - Title block: field by field. A change is marked "uncertain" if either side was flagged for review.
   - BOM: rows are paired by item number (when the part numbers are compatible), then leftovers by part number.
     Text is compared ignoring case, spaces and punctuation, so OCR noise like "BRK. 100" vs "BRK-100" is not a
     change; qty is compared as a number. Result: changed fields, added rows, removed rows.
   - Callouts (and, on vector sheets, any other text): identical text in the same place is unchanged, in another
     place "moved"; of the rest, the same kind close by (within 6% of the sheet) is "modified"; the rest is
     added/removed.
2. Vector geometry (both sheets are vector PDF/SVG)
   Every drawing item (each line / curve; see ingest.vector_items) and every text phrase gets a key
   (translation-free shape, position rounded to 1 pt). Counting keys on both sides cancels everything unchanged
   (a multiset intersection). Leftover pairs with the same shape a short distance apart are "moved". Horizontal and
   vertical lines that only got longer/shorter keep just the piece that differs. The leftovers are grouped into
   regions (union-find on nearby boxes): all-added = added, all-removed = removed, moved pieces form "moved"
   regions, anything mixed = modified.
3. Raster (a scan on either side)
   B's image is resized to A's size and aligned to it with ECC (translation only). Otsu turns both into ink masks.
   Ink in A with no B ink within a 5x5 neighbourhood is "removed", the reverse "added"; specks are ignored; the
   blobs are grouped into regions the same way.
4. Mesh
   Property deltas (size, volume, area, watertight), then the surfaces are sampled: points of B far from every
   point of A (KD-tree distance) are "added", the reverse "removed", grouped into 3D boxes.

Every 2D region has a sheet index and a bbox normalised to 0..1 (top-left origin), like all other rows.
"""
import difflib
import math
import re
from collections import defaultdict

import cv2
import numpy as np

SAME_PLACE = 0.01          # normalised centre distance: same position
NEAR = 0.06                # normalised centre distance: "modified" / "moved" partner search
GAP = 0.01                 # regions: changes closer than this (fraction of the sheet diagonal) are grouped
POS_QUANTUM = 1.0          # vector keys: positions rounded to 1 pt
AXIS_TOL = 0.6             # pt: lines this close to the same x / y are collinear
MIN_PIECE = 0.75           # pt: shorter leftover line pieces are ignored
RASTER_TOL = 5             # px: 5x5 dilation tolerance
RASTER_MIN_AREA = 12       # px: smaller ink blobs are scan noise
MESH_QUERY_POINTS = 20000
MESH_REF_POINTS = 120000
MESH_MIN_GROUP = 0.005     # fraction of query points: smaller 3D groups are ignored


# ------------------------------------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------------------------------------
def norm_key(v) -> str:
    """Comparison key for free text: upper case, no spaces, no punctuation ("BRK. 100" == "brk-100")."""
    return re.sub(r"[^A-Z0-9]", "", str(v).upper()) if v not in (None, "") else ""


def norm_item(v) -> str:
    """Item numbers keep their dots (2.1 is not 21), but ignore spaces and use '.' for ','."""
    return re.sub(r"\s", "", str(v or "")).replace(",", ".").upper()


def norm_text(v) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip().upper()


def ocr_same(a, b) -> bool:
    """Same text up to OCR noise: identical digits, letters at least 90% alike ("MiIL" == "MIL", "±" read as "+").
    Numbers never get the benefit of the doubt: "10 NM" vs "12 NM" is a change."""
    ka, kb = norm_key(a), norm_key(b)
    if re.sub(r"\D", "", ka) != re.sub(r"\D", "", kb):
        return False
    return ka == kb or difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.9


def _is_ocr(x) -> bool:
    return x.get("source") == "ocr"


def _num(v):
    """4.0 -> 4 so qty changes read naturally; other values unchanged."""
    return int(v) if isinstance(v, float) and v.is_integer() else v


def centre(b):
    return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)


def dist(a, b) -> float:
    (ax, ay), (bx, by) = centre(a), centre(b)
    return math.hypot(ax - bx, ay - by)


def union(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def cluster(boxes, gap: float, links=()) -> list[list[int]]:
    """Union-find: indices of boxes that are within `gap` of each other (plus explicit `links` pairs) end up in
    the same group."""
    n = len(boxes)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    if n:
        arr = np.array(boxes, dtype=float)
        for i in range(n - 1):
            dx = np.maximum(0, np.maximum(arr[i + 1:, 0] - arr[i, 2], arr[i, 0] - arr[i + 1:, 2]))
            dy = np.maximum(0, np.maximum(arr[i + 1:, 1] - arr[i, 3], arr[i, 1] - arr[i + 1:, 3]))
            for j in np.nonzero((dx <= gap) & (dy <= gap))[0]:
                join(i, i + 1 + int(j))
    for i, j in links:
        join(i, j)
    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    return list(groups.values())


# ------------------------------------------------------------------------------------------------------------
# 1. Metadata
# ------------------------------------------------------------------------------------------------------------
def diff_title_block(fields_a: list[dict], fields_b: list[dict], order=()) -> list[dict]:
    a = {f["field"]: f for f in fields_a}
    b = {f["field"]: f for f in fields_b}
    names = [n for n in order if n in a or n in b] + sorted((set(a) | set(b)) - set(order))
    out = []
    for name in names:
        fa, fb = a.get(name) or {}, b.get(name) or {}
        va, vb = fa.get("value"), fb.get("value")
        if norm_key(va) == norm_key(vb):
            continue
        out.append({"field": name, "old": va, "new": vb,
                    "uncertain": bool(fa.get("needs_review") or fb.get("needs_review") or not va or not vb),
                    "sheet_index": fb.get("sheet_index", fa.get("sheet_index")),
                    "bbox_a": fa.get("bbox"), "bbox_b": fb.get("bbox")})
    return out


BOM_FIELDS = ("part_number", "name", "qty", "material")


def _compatible(pa, pb) -> bool:
    return not norm_key(pa) or not norm_key(pb) or norm_key(pa) == norm_key(pb)


def _same(field, va, vb) -> bool:
    if field == "qty":
        if va is None or vb is None:
            return va is None and vb is None
        return abs(float(va) - float(vb)) < 1e-9
    return norm_key(va) == norm_key(vb)


def _row_brief(r):
    return {k: _num(r.get(k)) for k in ("item_no", "part_number", "name", "qty", "material")} | \
        {"sheet_index": r.get("sheet_index"), "bbox": r.get("bbox")}


def diff_bom(rows_a: list[dict], rows_b: list[dict]) -> dict:
    left_a, left_b = list(rows_a), list(rows_b)
    pairs = []
    for a in list(left_a):                                   # pass 1: same item number, compatible part number
        b = next((b for b in left_b if norm_item(b["item_no"]) == norm_item(a["item_no"]) and norm_item(a["item_no"])
                  and _compatible(a.get("part_number"), b.get("part_number"))), None)
        if b:
            pairs.append((a, b))
            left_a.remove(a)
            left_b.remove(b)
    for a in list(left_a):                                   # pass 2: same part number (item renumbered)
        if not norm_key(a.get("part_number")):
            continue
        b = next((b for b in left_b if norm_key(b.get("part_number")) == norm_key(a["part_number"])), None)
        if b:
            pairs.append((a, b))
            left_a.remove(a)
            left_b.remove(b)

    changed = []
    for a, b in pairs:
        fields = (("item_no",) if norm_item(a["item_no"]) != norm_item(b["item_no"]) else ()) + BOM_FIELDS
        for f in fields:
            if not _same(f, a.get(f), b.get(f)):
                changed.append({"item_no": b["item_no"], "item_no_a": a["item_no"], "part_number": b.get("part_number")
                                or a.get("part_number"), "field": f, "old": _num(a.get(f)), "new": _num(b.get(f)),
                                "uncertain": bool(a.get("needs_review") or b.get("needs_review")),
                                "sheet_index": b.get("sheet_index"), "bbox_a": a.get("bbox"), "bbox_b": b.get("bbox")})
    return {"changed": changed, "added": [_row_brief(r) for r in left_b], "removed": [_row_brief(r) for r in left_a]}


def diff_texts(items_a: list[dict], items_b: list[dict], same_kind: bool) -> dict:
    """Pair text items ({text, sheet_index, bbox normalised, kind?, critical?}) as described in the docstring."""
    left_a, left_b = list(range(len(items_a))), list(range(len(items_b)))
    moved, modified = [], []

    def greedy(pred, max_d):
        cands = sorted((dist(items_a[i]["bbox"], items_b[j]["bbox"]), i, j) for i in left_a for j in left_b
                       if items_a[i]["sheet_index"] == items_b[j]["sheet_index"] and pred(items_a[i], items_b[j]))
        out = []
        for d, i, j in cands:
            if d <= max_d and i in left_a and j in left_b:
                left_a.remove(i)
                left_b.remove(j)
                out.append((d, i, j))
        return out

    def same(a, b):
        if norm_text(a["text"]) == norm_text(b["text"]):
            return True
        return (_is_ocr(a) or _is_ocr(b)) and ocr_same(a["text"], b["text"])

    for d, i, j in greedy(same, math.inf):
        if d > SAME_PLACE:
            moved.append(_text_pair(items_a[i], items_b[j]))
    for _, i, j in greedy(lambda a, b: not same_kind or a.get("kind") == b.get("kind"), NEAR):
        modified.append(_text_pair(items_a[i], items_b[j]))
    return {"modified": modified, "moved": moved,
            "added": [_text_one(items_b[j]) for j in left_b], "removed": [_text_one(items_a[i]) for i in left_a]}


def _text_pair(a, b):
    out = {"old": a["text"], "new": b["text"], "sheet_index": b["sheet_index"], "bbox_a": a["bbox"],
           "bbox_b": b["bbox"]}
    if "kind" in a or "kind" in b:
        out["kind"] = b.get("kind") or a.get("kind")
    if "critical" in a or "critical" in b:
        out["critical"] = bool(a.get("critical") or b.get("critical"))
    out["uncertain"] = _is_ocr(a) or _is_ocr(b)
    return out


def _text_one(x):
    out = {"text": x["text"], "sheet_index": x["sheet_index"], "bbox": x["bbox"]}
    for k in ("kind", "critical"):
        if k in x:
            out[k] = x[k]
    out["uncertain"] = _is_ocr(x)
    return out


def other_text(segments: list[dict], sheet_index: int, w: float, h: float, covered: list[list[float]]) -> list[dict]:
    """Sheet text phrases that do not overlap a title-block field, BOM row or callout (those are diffed above)."""
    out = []
    for s in segments:
        x0, y0, x1, y1 = s["bbox"]
        b = [x0 / w, y0 / h, x1 / w, y1 / h]
        if any(min(b[2], c[2]) > max(b[0], c[0]) and min(b[3], c[3]) > max(b[1], c[1]) for c in covered):
            continue                                        # overlaps a known field / row / callout
        out.append({"text": s["text"], "sheet_index": sheet_index, "bbox": [round(v, 5) for v in b]})
    return out


# ------------------------------------------------------------------------------------------------------------
# 2. Vector geometry
# ------------------------------------------------------------------------------------------------------------
def _key(tok):
    return (tok["shape"], round(tok["bbox"][0] / POS_QUANTUM), round(tok["bbox"][1] / POS_QUANTUM))


def _axis_line(tok):
    """('h', y, x0, x1) / ('v', x, y0, y1) for straight horizontal / vertical lines, else None."""
    if tok["kind"] != "l":
        return None
    (ax, ay), (bx, by) = tok["pts"]
    if abs(ay - by) <= 0.01:
        return ("h", (ay + by) / 2, min(ax, bx), max(ax, bx))
    if abs(ax - bx) <= 0.01:
        return ("v", (ax + bx) / 2, min(ay, by), max(ay, by))
    return None


def _subtract(iv, others):
    """Parts of interval iv=(a, b) not covered by the intervals in `others`."""
    pieces = [iv]
    for oa, ob in others:
        nxt = []
        for a, b in pieces:
            if ob <= a or oa >= b:
                nxt.append((a, b))
                continue
            if oa > a:
                nxt.append((a, oa))
            if ob < b:
                nxt.append((ob, b))
        pieces = nxt
    return [(a, b) for a, b in pieces if b - a >= MIN_PIECE]


def _trim_collinear(rem, add):
    """Lines that were only lengthened / shortened: keep just the part that differs."""
    def split(tokens):
        straight, other = [], []
        for t in tokens:
            (straight if _axis_line(t) else other).append(t)
        return straight, other

    rem_s, rem_o = split(rem)
    add_s, add_o = split(add)

    def pieces(mine, theirs):
        out = []
        for t in mine:
            o, pos, a, b = _axis_line(t)
            cover = [(c, d) for (oo, pp, c, d) in map(_axis_line, theirs) if oo == o and abs(pp - pos) <= AXIS_TOL]
            for pa, pb in _subtract((a, b), cover):
                bbox = [pa, pos, pb, pos] if o == "h" else [pos, pa, pos, pb]
                out.append({**t, "bbox": bbox, "piece": True})
        return out

    return pieces(rem_s, add_s) + rem_o, pieces(add_s, rem_s) + add_o


def vector_sheet_diff(tokens_a: list[dict], tokens_b: list[dict], w: float, h: float) -> list[dict]:
    """tokens: drawing items (ingest.vector_items) plus text phrases as {kind:'t', shape:'t'+text, bbox}."""
    diag = math.hypot(w, h)
    rem, add, moves = vector_changes(tokens_a, tokens_b, diag)
    return _vector_regions(rem, add, moves, w, h)


def vector_changes(tokens_a, tokens_b, diag):
    """The individual changes: (removed tokens, added tokens, moved (old, new) pairs)."""
    count_a, count_b = defaultdict(list), defaultdict(list)
    for t in tokens_a:
        count_a[_key(t)].append(t)
    for t in tokens_b:
        count_b[_key(t)].append(t)
    rem, add = [], []
    for k in set(count_a) | set(count_b):                  # multiset intersection: equal counts cancel
        a, b = count_a.get(k, []), count_b.get(k, [])
        n = min(len(a), len(b))
        rem += a[n:]
        add += b[n:]

    moves = []                                           # same shape a short way off: moved
    by_shape = defaultdict(lambda: ([], []))
    for t in rem:
        by_shape[t["shape"]][0].append(t)
    for t in add:
        by_shape[t["shape"]][1].append(t)
    used_r, used_a = set(), set()
    for shape, (rs, ads) in by_shape.items():
        if not rs or not ads:
            continue
        cands = sorted((dist(r["bbox"], a["bbox"]), i, j) for i, r in enumerate(rs) for j, a in enumerate(ads))
        done_i, done_j = set(), set()
        for d, i, j in cands:
            if d <= NEAR * diag and i not in done_i and j not in done_j:
                done_i.add(i)
                done_j.add(j)
                moves.append((rs[i], ads[j]))
                used_r.add(id(rs[i]))
                used_a.add(id(ads[j]))
    rem = [t for t in rem if id(t) not in used_r]
    add = [t for t in add if id(t) not in used_a]
    rem, add = _trim_collinear(rem, add)
    return rem, add, moves


def _geom(t):
    """A change's shape for grouping: a line segment (lines and line pieces) or a rectangle (everything else)."""
    if t["kind"] == "l":
        if t.get("piece"):
            return ("seg", tuple(t["bbox"]))
        (ax, ay), (bx, by) = t["pts"]
        return ("seg", (ax, ay, bx, by))
    return ("rect", tuple(t["bbox"]))


def _pt_seg(px, py, s):
    ax, ay, bx, by = s
    dx, dy = bx - ax, by - ay
    k = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + k * dx), py - (ay + k * dy))


def _pt_rect(px, py, r):
    return math.hypot(max(r[0] - px, 0, px - r[2]), max(r[1] - py, 0, py - r[3]))


def _seg_rect(s, r):
    ax, ay, bx, by = s
    for t in [i / 8 for i in range(9)]:                      # a line running through a box touches it
        if _pt_rect(ax + t * (bx - ax), ay + t * (by - ay), r) == 0:
            return 0.0
    corners = ((r[0], r[1]), (r[2], r[1]), (r[0], r[3]), (r[2], r[3]))
    return min(_pt_rect(ax, ay, r), _pt_rect(bx, by, r), min(_pt_seg(x, y, s) for x, y in corners))


def _near(g1, g2, gap) -> bool:
    """Two lines join a group only where one ENDS at the other (a leader crossing an edge does not join them);
    text, curves and fills join by distance."""
    (k1, a), (k2, b) = g1, g2
    if k1 == "seg" and k2 == "seg":
        return min(_pt_seg(a[0], a[1], b), _pt_seg(a[2], a[3], b), _pt_seg(b[0], b[1], a), _pt_seg(b[2], b[3], a)) <= gap
    if k1 == "seg":
        return _seg_rect(a, b) <= gap
    if k2 == "seg":
        return _seg_rect(b, a) <= gap
    return max(b[0] - a[2], a[0] - b[2], 0) <= gap and max(b[1] - a[3], a[1] - b[3], 0) <= gap


def cluster_shapes(geoms, gap) -> list[list[int]]:
    """Union-find over vector changes using _near (they are few, so a simple double loop is fine)."""
    n = len(geoms)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(n):
        for j in range(i + 1, n):
            if _near(geoms[i], geoms[j], gap):
                parent[find(j)] = find(i)
    groups = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    return list(groups.values())


def _vector_regions(rem, add, moves, w, h):
    diag = math.hypot(w, h)
    changes = [("removed", t) for t in rem] + [("added", t) for t in add]
    groups = cluster_shapes([_geom(t) for _, t in changes], GAP * diag)
    regions = _regions(changes, GAP * diag, w, h, method="vector", groups=groups)
    mv_boxes, links = [], []
    for r, a in moves:
        links.append((len(mv_boxes), len(mv_boxes) + 1))
        mv_boxes += [r["bbox"], a["bbox"]]
    for group in cluster(mv_boxes, GAP * diag, links):
        old = union([mv_boxes[i] for i in group if i % 2 == 0])
        new = union([mv_boxes[i] for i in group if i % 2 == 1])
        texts = [moves[i // 2][0].get("text") for i in group if i % 2 == 0 and moves[i // 2][0].get("text")]
        regions.append({"kind": "moved", "bbox": _nbox(union([old, new]), w, h), "bbox_a": _nbox(old, w, h),
                        "bbox_b": _nbox(new, w, h), "counts": {"moved": len(group) // 2}, "method": "vector",
                        "texts_removed": texts, "texts_added": texts})
    return regions


def _nbox(b, w, h):
    if b is None:
        return None
    pad = 0.002 * max(w, h)                                 # a hairline still gets a visible box
    x0, y0, x1, y1 = b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad
    return [round(min(max(x0 / w, 0), 1), 5), round(min(max(y0 / h, 0), 1), 5),
            round(min(max(x1 / w, 0), 1), 5), round(min(max(y1 / h, 0), 1), 5)]


def _regions(changes, gap, w, h, method, groups=None):
    """changes: [(kind, {bbox, text?})] -> regions, kind added / removed / modified."""
    out = []
    for group in groups if groups is not None else cluster([c[1]["bbox"] for c in changes], gap):
        kinds = {changes[i][0] for i in group}
        kind = kinds.pop() if len(kinds) == 1 else "modified"
        out.append({"kind": kind, "bbox": _nbox(union([changes[i][1]["bbox"] for i in group]), w, h),
                    "counts": {k: sum(1 for i in group if changes[i][0] == k) for k in ("added", "removed")},
                    "method": method,
                    "texts_removed": [changes[i][1]["text"] for i in group
                                      if changes[i][0] == "removed" and changes[i][1].get("text")],
                    "texts_added": [changes[i][1]["text"] for i in group
                                    if changes[i][0] == "added" and changes[i][1].get("text")]})
    return out


def text_tokens(segments: list[dict]) -> list[dict]:
    return [{"kind": "t", "shape": "t" + s["text"], "bbox": s["bbox"], "text": s["text"]} for s in segments]


# ------------------------------------------------------------------------------------------------------------
# 3. Raster
# ------------------------------------------------------------------------------------------------------------
def _ink(gray):
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    return mask


def align_translation(gray_a, gray_b):
    """Shift that best lines B up with A (ECC, translation only, estimated at 1/4 size). (dx, dy) in A pixels."""
    f = 0.25
    a = cv2.resize(255 - gray_a, None, fx=f, fy=f, interpolation=cv2.INTER_AREA).astype(np.float32)
    b = cv2.resize(255 - gray_b, None, fx=f, fy=f, interpolation=cv2.INTER_AREA).astype(np.float32)
    warp = np.eye(2, 3, dtype=np.float32)
    try:
        _, warp = cv2.findTransformECC(a, b, warp, cv2.MOTION_TRANSLATION,
                                       (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 100, 1e-5), None, 5)
    except cv2.error:
        return 0.0, 0.0
    return float(warp[0, 2] / f), float(warp[1, 2] / f)


def raster_sheet_diff(gray_a: np.ndarray, gray_b: np.ndarray) -> tuple[list[dict], dict]:
    """Regions (normalised to A's image) + info about the alignment."""
    h, w = gray_a.shape
    if gray_b.shape != gray_a.shape:
        gray_b = cv2.resize(gray_b, (w, h), interpolation=cv2.INTER_AREA)
    dx, dy = align_translation(gray_a, gray_b)
    m = np.float32([[1, 0, dx], [0, 1, dy]])
    gray_b = cv2.warpAffine(gray_b, m, (w, h), flags=cv2.INTER_LINEAR + cv2.WARP_INVERSE_MAP, borderValue=255)
    ink_a, ink_b = _ink(gray_a), _ink(gray_b)
    kernel = np.ones((RASTER_TOL, RASTER_TOL), np.uint8)
    removed = cv2.bitwise_and(ink_a, cv2.bitwise_not(cv2.dilate(ink_b, kernel)))
    added = cv2.bitwise_and(ink_b, cv2.bitwise_not(cv2.dilate(ink_a, kernel)))

    changes = []
    for kind, mask in (("removed", removed), ("added", added)):
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for x, y, bw, bh, area in stats[1:].tolist():
            if area >= RASTER_MIN_AREA:
                changes.append((kind, {"bbox": [x, y, x + bw, y + bh], "area": area}))
    regions = _regions(changes, GAP * math.hypot(w, h), w, h, method="raster")
    for r in regions:
        r.pop("texts_removed")
        r.pop("texts_added")
    return regions, {"shift_px": [round(dx, 2), round(dy, 2)], "size_px": [w, h]}


# ------------------------------------------------------------------------------------------------------------
# 4. Mesh
# ------------------------------------------------------------------------------------------------------------
def mesh_property_deltas(pa: dict, pb: dict) -> dict:
    return {"extents_a": pa["extents"], "extents_b": pb["extents"],
            "extents_delta": [round(b - a, 4) for a, b in zip(pa["extents"], pb["extents"])],
            "volume_a": pa["volume"], "volume_b": pb["volume"], "volume_delta": round(pb["volume"] - pa["volume"], 3),
            "area_delta": round(pb["area"] - pa["area"], 3),
            "watertight_a": pa["watertight"], "watertight_b": pb["watertight"]}


def _sample(mesh, count, seed):
    import trimesh
    try:
        pts, _ = trimesh.sample.sample_surface(mesh, count, seed=seed)
    except TypeError:                                       # older trimesh without `seed`
        np.random.seed(seed)
        pts, _ = trimesh.sample.sample_surface(mesh, count)
    return np.asarray(pts)


def _groups_3d(points, radius, min_size):
    from scipy.spatial import cKDTree
    if len(points) == 0:
        return []
    pairs = cKDTree(points).query_pairs(radius, output_type="ndarray")
    parent = np.arange(len(points))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j in pairs:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri
    roots = np.array([find(i) for i in range(len(points))])
    out = []
    for r in np.unique(roots):
        idx = np.nonzero(roots == r)[0]
        if len(idx) >= min_size:
            p = points[idx]
            out.append({"bounds": [np.round(p.min(0), 2).tolist(), np.round(p.max(0), 2).tolist()],
                        "points": int(len(idx))})
    return sorted(out, key=lambda g: -g["points"])


def mesh_surface_diff(path_a, path_b) -> dict:
    """Added / removed surface regions as 3D boxes (in the meshes' own units)."""
    import trimesh
    from scipy.spatial import cKDTree
    ma, mb = trimesh.load(path_a, force="mesh"), trimesh.load(path_b, force="mesh")
    diag = float(np.linalg.norm(np.ptp(np.vstack([ma.bounds, mb.bounds]), axis=0)))
    tol = 0.01 * diag
    ref_a, ref_b = _sample(ma, MESH_REF_POINTS, 1), _sample(mb, MESH_REF_POINTS, 2)
    q_a, q_b = _sample(ma, MESH_QUERY_POINTS, 3), _sample(mb, MESH_QUERY_POINTS, 4)
    far_b = q_b[cKDTree(ref_a).query(q_b)[0] > tol]          # on B, nowhere near A: added
    far_a = q_a[cKDTree(ref_b).query(q_a)[0] > tol]          # on A, nowhere near B: removed
    spacing = math.sqrt(max(mb.area, ma.area) / MESH_QUERY_POINTS)
    min_size = max(5, int(MESH_MIN_GROUP * MESH_QUERY_POINTS))
    return {"tolerance": round(tol, 4),
            "added_regions_3d": _groups_3d(far_b, 3 * spacing, min_size),
            "removed_regions_3d": _groups_3d(far_a, 3 * spacing, min_size)}


# ------------------------------------------------------------------------------------------------------------
# Summary
# ------------------------------------------------------------------------------------------------------------
def summarize(result: dict) -> list[str]:
    lines = []
    for s in result.get("sheets", {}).get("added", []):
        lines.append(f"Sheet {s + 1} added")
    for s in result.get("sheets", {}).get("removed", []):
        lines.append(f"Sheet {s + 1} removed")
    for c in result.get("title_block", []):
        lines.append(f"Title block: {c['field']} {c['old'] or '(empty)'} → {c['new'] or '(empty)'}"
                     + (" (uncertain)" if c["uncertain"] else ""))
    bom = result.get("bom") or {}
    for c in bom.get("changed", []):
        pn = f" ({c['part_number']})" if c.get("part_number") else ""
        lines.append(f"BOM item {c['item_no']}{pn}: {c['field']} {c['old']} → {c['new']}"
                     + (" (uncertain)" if c["uncertain"] else ""))
    for r in bom.get("added", []):
        lines.append(f"BOM item {r['item_no']} {r['part_number'] or ''} {r['name'] or ''} added (qty {r['qty']})"
                     .replace("  ", " "))
    for r in bom.get("removed", []):
        lines.append(f"BOM item {r['item_no']} {r['part_number'] or ''} {r['name'] or ''} removed".replace("  ", " "))
    co = result.get("callouts") or {}

    def what(c):
        return "Critical callout" if c.get("critical") else "Callout"

    def unsure(c):
        return " (uncertain: OCR)" if c.get("uncertain") else ""
    for c in co.get("modified", []):
        lines.append(f"{what(c)} changed: {c['old']} → {c['new']}{unsure(c)}")
    for c in co.get("moved", []):
        lines.append(f"Callout moved: {c['old']}{unsure(c)}")
    for c in co.get("added", []):
        lines.append(f"{what(c)} added: {c['text']}{unsure(c)}")
    for c in co.get("removed", []):
        lines.append(f"{what(c)} removed: {c['text']}{unsure(c)}")
    tx = result.get("text") or {}
    for c in tx.get("modified", []):
        lines.append(f"Text changed: {c['old']} → {c['new']}")
    for c in tx.get("added", []):
        lines.append(f"Text added: {c['text']}")
    for c in tx.get("removed", []):
        lines.append(f"Text removed: {c['text']}")
    by_sheet = defaultdict(lambda: defaultdict(int))
    methods = {}
    for r in result.get("regions", []):
        by_sheet[r["sheet_index"]][r["kind"]] += 1
        methods[r["sheet_index"]] = r["method"]
    for s in sorted(by_sheet):
        parts = ", ".join(f"{n} {k}" for k, n in sorted(by_sheet[s].items()))
        lines.append(f"Sheet {s + 1}: changed regions: {parts} ({methods[s]} comparison)")
    mesh = result.get("mesh")
    if mesh:
        names = ("X", "Y", "Z")
        for i, d in enumerate(mesh["extents_delta"]):
            if abs(d) > 1e-6:
                lines.append(f"Mesh: size {names[i]} {mesh['extents_a'][i]:g} → {mesh['extents_b'][i]:g}")
        if abs(mesh["volume_delta"]) > 1e-6:
            lines.append(f"Mesh: volume {mesh['volume_delta']:+,.1f} ({mesh['volume_a']:,.1f} → {mesh['volume_b']:,.1f})")
        if mesh["watertight_a"] != mesh["watertight_b"]:
            lines.append(f"Mesh: watertight {mesh['watertight_a']} → {mesh['watertight_b']}")
        for g in mesh.get("added_regions_3d", []):
            lines.append(f"Mesh: material added in box {g['bounds'][0]} – {g['bounds'][1]}")
        for g in mesh.get("removed_regions_3d", []):
            lines.append(f"Mesh: surface only in Rev A, box {g['bounds'][0]} – {g['bounds'][1]}")
    if not lines:
        lines.append("No differences found")
    return lines
