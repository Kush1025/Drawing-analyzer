"""Words, segments and bounding-box helpers shared by the whole pipeline.

Plain dicts, no classes, so they go straight into JSON files:

    word    = {"text": "120.00", "bbox": [x0, y0, x1, y1], "rot": 0, "conf": 1.0, "size": 8.0}
    segment = same keys + "words": [indices into the word list]

- bbox is in the sheet's native units (PDF points for vector files, pixels for images) with a TOP-LEFT origin.
  Only when rows go into the database are boxes converted to 0..1 (`normalize_bbox`).
- rot is the reading direction in degrees counter-clockwise, snapped to 0/90/180/270. A vertical dimension that
  reads bottom-to-top has rot = 90.
- conf is 1.0 for vector text (it is exact) and the OCR confidence (0..1) for scanned text.
- size is the font size (vector) or the text height (OCR), used to judge what counts as a "big gap".

A *segment* is a phrase: words on the same line, in reading order, with no big gap between them. In "120.00 ±0.10"
the space is small, so it is one segment. The cells of a GD&T frame ("POS", "Ø0.20 M", "A", "B") are boxed far apart,
so they become separate segments; the callout parser stitches them back together later.

`group_segments` works purely from geometry (it does not need to know which PDF "line" a word came from), so OCR
words in Phase 4 go through the very same function.
"""
import math


def rot_from_dir(direction) -> int:
    """PyMuPDF line direction (cos, sin) with y pointing DOWN -> angle 0/90/180/270 counter-clockwise.

    Normal text has dir (1, 0) -> 0. Text reading bottom-to-top has dir (0, -1) -> 90.
    """
    dx, dy = direction
    angle = math.degrees(math.atan2(-dy, dx))
    return int(round(angle / 90.0)) * 90 % 360


def union_bbox(boxes) -> list[float]:
    """Smallest box containing all the given boxes."""
    boxes = list(boxes)
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def normalize_bbox(bbox, width, height) -> list[float]:
    """Native-unit box -> [x0, y0, x1, y1] as fractions 0..1 of the sheet, clamped into the sheet."""
    def clamp(v):
        return min(1.0, max(0.0, v))
    x0, y0, x1, y1 = bbox
    return [round(clamp(x0 / width), 5), round(clamp(y0 / height), 5),
            round(clamp(x1 / width), 5), round(clamp(y1 / height), 5)]


def denormalize_bbox(bbox, width, height) -> list[float]:
    """0..1 box -> native units."""
    x0, y0, x1, y1 = bbox
    return [x0 * width, y0 * height, x1 * width, y1 * height]


def _axes(bbox, rot):
    """Rewrite a box as (along_start, along_end, across_start, across_end) in the reading direction.

    "along" grows in the direction you read; "across" is perpendicular (which line you are on).
    """
    x0, y0, x1, y1 = bbox
    if rot == 90:      # reads upward
        return -y1, -y0, x0, x1
    if rot == 180:     # upside down, reads right-to-left
        return -x1, -x0, -y1, -y0
    if rot == 270:     # reads downward
        return y0, y1, -x1, -x0
    return x0, x1, y0, y1


def _make_segment(words, idx) -> dict:
    ws = [words[i] for i in idx]
    return {
        "text": " ".join(w["text"] for w in ws),
        "bbox": [round(v, 2) for v in union_bbox(w["bbox"] for w in ws)],
        "rot": ws[0]["rot"],
        "conf": round(min(w["conf"] for w in ws), 3),
        "size": round(max(w["size"] for w in ws), 2),
        "words": list(idx),
    }


def group_segments(words, gap_factor: float = 1.6) -> list[dict]:
    """Group words into segments (phrases).

    1. Split words by rotation.
    2. Put words into lines: sorted by the centre of their "across" coordinate, a word joins the current line when
       its centre is within half a font size of the line's centre.
    3. Within a line, sort by reading order and start a new segment whenever the gap to the previous word is
       larger than gap_factor x font size.
    """
    segments = []
    for rot in sorted({w["rot"] for w in words}):
        items = []
        for i, w in enumerate(words):
            if w["rot"] != rot:
                continue
            a0, a1, c0, c1 = _axes(w["bbox"], rot)
            items.append((i, a0, a1, (c0 + c1) / 2, w["size"]))
        items.sort(key=lambda t: t[3])

        lines, current, centre = [], [], None
        for it in items:
            if current and abs(it[3] - centre) <= 0.5 * max(it[4], current[-1][4]):
                current.append(it)
                centre = sum(t[3] for t in current) / len(current)
            else:
                if current:
                    lines.append(current)
                current, centre = [it], it[3]
        if current:
            lines.append(current)

        for line in lines:
            line.sort(key=lambda t: t[1])
            run = [line[0]]
            for prev, it in zip(line, line[1:]):
                gap = it[1] - max(t[2] for t in run)
                if gap > gap_factor * max(prev[4], it[4]):
                    segments.append(_make_segment(words, [t[0] for t in run]))
                    run = []
                run.append(it)
            segments.append(_make_segment(words, [t[0] for t in run]))

    # Reading order on the page: top to bottom, then left to right
    segments.sort(key=lambda s: (round(s["bbox"][1], 0), s["bbox"][0]))
    return segments
