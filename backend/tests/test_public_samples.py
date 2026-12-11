"""Real drawings from the public FloorPlanCAD dataset (see samples/floorplancad/README.md).

samples/fetch_floorplancad.py makes a Rev B of each drawing with three known edits (erase, new wall + door, shifted
block) and records their boxes in samples/floorplancad/expected.json. Here the raster diff runs on each pair:
- every recorded edit must overlap at least one detected region (IoU >= 0.1, or one box's centre inside the other);
- every detected region must overlap a recorded edit: B is exactly A plus the edits, so anything else is a false
  alarm.
If the files are not there (not fetched yet), the dataset test is skipped and the rest of the suite runs offline.
"""
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from app.pipeline import diff
from app.pipeline.ingest import flatten_alpha, read_image_pages

FOLDER = Path(__file__).resolve().parents[2] / "samples" / "floorplancad"
EXPECTED = FOLDER / "expected.json"


def _pairs():
    if not EXPECTED.exists():
        return []
    return json.loads(EXPECTED.read_text(encoding="utf-8"))["pairs"]


def _files_present() -> bool:
    pairs = _pairs()
    return bool(pairs) and all((FOLDER / p[k]).exists() for p in pairs for k in ("rev_a", "rev_b"))


needs_files = pytest.mark.skipif(
    not _files_present(),
    reason="FloorPlanCAD samples not downloaded: run samples/fetch_floorplancad.py (see its docstring)")


def gray(path: Path) -> np.ndarray:
    """Read like the app does (transparency flattened onto white), then to gray."""
    return cv2.cvtColor(read_image_pages(path)[0], cv2.COLOR_BGR2GRAY)


def iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    area = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / area if area > 0 else 0.0


def centre_inside(a, b) -> bool:
    cx, cy = (a[0] + a[2]) / 2, (a[1] + a[3]) / 2
    return b[0] <= cx <= b[2] and b[1] <= cy <= b[3]


def match(a, b) -> bool:
    return iou(a, b) >= 0.1 or centre_inside(a, b) or centre_inside(b, a)


def edit_boxes(edit):
    """A shifted block changes both where it was and where it went."""
    return [edit["bbox"]] + ([edit["bbox_to"]] if "bbox_to" in edit else [])


@needs_files
@pytest.mark.parametrize("pair", _pairs(), ids=lambda p: p["name"])
def test_raster_diff_finds_every_edit(pair):
    a, b = gray(FOLDER / pair["rev_a"]), gray(FOLDER / pair["rev_b"])
    assert a.mean() > 200, "background should read as white paper, not black"
    regions, info = diff.raster_sheet_diff(a, b)
    assert max(abs(v) for v in info["shift_px"]) < 1.0      # same drawing: no alignment shift needed

    for edit in pair["edits"]:
        assert any(match(r["bbox"], box) for r in regions for box in edit_boxes(edit)), \
            f"{pair['name']}: edit not found: {edit['what']} {edit['bbox']}"
    all_edit_boxes = [box for e in pair["edits"] for box in edit_boxes(e)]
    for r in regions:
        assert any(match(r["bbox"], box) for box in all_edit_boxes), \
            f"{pair['name']}: false alarm at {r['bbox']} ({r['kind']})"


def test_transparent_png_reads_as_white_paper(tmp_path):
    """FloorPlanCAD PNGs (and many exports) have a transparent background that hides black pixels."""
    img = np.zeros((40, 40, 4), np.uint8)                    # fully transparent, black underneath
    img[18:22, 5:35] = (60, 85, 85, 255)                    # one opaque line
    path = tmp_path / "transparent.png"
    cv2.imencode(".png", img)[1].tofile(str(path))

    page = read_image_pages(path)[0]
    assert page.shape == (40, 40, 3)
    assert (page[0, 0] == 255).all()                        # background: white, not black
    assert tuple(page[20, 20]) == (60, 85, 85)              # the line keeps its colour
    half = flatten_alpha(np.array([[[0, 0, 0, 128]]], np.uint8))
    assert 126 <= int(half[0, 0, 0]) <= 128                 # half-transparent black -> mid grey
