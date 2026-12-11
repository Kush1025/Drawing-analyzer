"""Fetch 3 real drawings from the public FloorPlanCAD dataset and make a "Rev B" of each with known edits.

Why: the synthetic samples (generate_samples.py) prove the pipeline end to end, but the brief also asks for real
public data. FloorPlanCAD (Fan et al., ICCV 2021) is a large set of real architectural CAD drawings; Voxel51 hosts a
copy on Hugging Face that fiftyone can download sample by sample.

Setup (once; fiftyone is big, so it lives in its own venv and never touches the backend's):
    python -m venv samples/.venv-fetch
    samples\\.venv-fetch\\Scripts\\pip install fiftyone huggingface_hub opencv-python-headless numpy
Run (from the project root):
    samples\\.venv-fetch\\Scripts\\python samples/fetch_floorplancad.py             # the 3 committed pairs
    samples\\.venv-fetch\\Scripts\\python samples/fetch_floorplancad.py --count 10  # more pairs
The default (3) reproduces the committed files exactly; a bigger count adds more pairs.

What it does:
1. ``load_from_hub("Voxel51/FloorPlanCAD", max_samples=n)`` downloads the first n drawings (default 3): 1000x1000 PNGs with a
   transparent background, into fiftyone's cache.
2. Each one is copied unchanged to ``samples/floorplancad/<name>_revA.png`` (downscaled only if over ~3 MB).
3. ``<name>_revB.png`` = Rev A plus three deterministic edits (a fixed seed per drawing, so every run gives the same
   files). Edits go only where they make sense and never overlap each other:
   - erase:  one block of line-work is removed (made transparent),
   - add:    a new wall (a thick line) and a door (leaf + quarter-circle swing) are drawn in an empty area,
   - shift:  one block of line-work is cut and pasted a short distance away.
4. ``samples/floorplancad/expected.json`` records every edit's box, normalised 0..1 with a top-left origin, so the
   test (backend/tests/test_public_samples.py) can check that the raster diff finds each one.

Licence: see samples/floorplancad/README.md (attribution, non-commercial use, Rev B images are modified).
fiftyone's anonymous usage tracking is switched off below.
"""
import argparse
import json
import os
import shutil
from pathlib import Path

os.environ.setdefault("FIFTYONE_DO_NOT_TRACK", "true")

import cv2  # noqa: E402
import numpy as np  # noqa: E402

DATASET = "Voxel51/FloorPlanCAD"
COUNT = 3
SEED = 20260301
MAX_BYTES = 3_000_000
OUT = Path(__file__).resolve().parent / "floorplancad"
INK = (60, 85, 85, 255)          # BGRA, close to the dataset's own line colour
MARGIN = 0.02                    # edits keep this far apart (fraction of the image side)


# ------------------------------------------------------------------------------------------------------------
# Image helpers
# ------------------------------------------------------------------------------------------------------------
def read_png(path: Path) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGRA)
    elif img.shape[2] == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    return img


def write_png(path: Path, img: np.ndarray) -> None:
    ok, buf = cv2.imencode(".png", img, [cv2.IMWRITE_PNG_COMPRESSION, 9])
    assert ok
    buf.tofile(str(path))


def ink_mask(img: np.ndarray) -> np.ndarray:
    """Pixels that are drawn: opaque and not white."""
    return (img[..., 3] > 0) & (img[..., :3].min(axis=2) < 200)


def norm(box, w, h):
    x0, y0, x1, y1 = box
    return [round(x0 / w, 4), round(y0 / h, 4), round(x1 / w, 4), round(y1 / h, 4)]


def overlaps(a, b, pad):
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


# ------------------------------------------------------------------------------------------------------------
# Choosing where to edit
# ------------------------------------------------------------------------------------------------------------
def pick_box(rng, ink, size, taken, pad, want_ink: bool, tries=4000):
    """A size x size box with lots of ink (want_ink) or almost none, not near the boxes already taken."""
    h, w = ink.shape
    best = None
    for _ in range(tries):
        x0 = int(rng.integers(pad, w - size - pad))
        y0 = int(rng.integers(pad, h - size - pad))
        box = (x0, y0, x0 + size, y0 + size)
        if any(overlaps(box, t, pad) for t in taken):
            continue
        density = ink[y0:y0 + size, x0:x0 + size].mean()
        if want_ink and density >= 0.04:
            return box
        if not want_ink and density <= 0.002:
            return box
        score = density if want_ink else -density
        if best is None or score > best[0]:
            best = (score, box)
    if best is None:
        raise RuntimeError("no room for an edit")
    return best[1]


def make_rev_b(rev_a: np.ndarray, seed: int):
    """Rev A + erase / add wall+door / shift. Returns (image, edits with pixel boxes)."""
    rng = np.random.default_rng(seed)
    img = rev_a.copy()
    h, w = img.shape[:2]
    side = min(w, h)
    pad = int(MARGIN * side)
    ink = ink_mask(rev_a)
    taken, edits = [], []

    # 1. erase a block of line-work
    s = int(0.07 * side)
    box = pick_box(rng, ink, s, taken, pad, want_ink=True)
    x0, y0, x1, y1 = box
    img[y0:y1, x0:x1] = 0                                   # fully transparent, like the background
    taken.append(box)
    edits.append({"what": "erased block of line-work", "kind": "removed", "box": box})

    # 2. a new wall and a door with its swing, in an empty area
    s = int(0.16 * side)
    box = pick_box(rng, ink, s, taken, pad, want_ink=False)
    x0, y0, x1, y1 = box
    wall_y = y0 + s // 5
    cv2.line(img, (x0, wall_y), (x1, wall_y), INK, thickness=max(3, side // 250), lineType=cv2.LINE_8)
    r = int(0.45 * s)
    hx, hy = x0 + s // 4, wall_y                            # door hinge on the wall
    cv2.line(img, (hx, hy), (hx, hy + r), INK, thickness=2, lineType=cv2.LINE_8)            # door leaf
    cv2.ellipse(img, (hx, hy), (r, r), 0, 0, 90, INK, thickness=1, lineType=cv2.LINE_8)     # swing arc
    drawn = ink_mask(img) & ~ink
    ys, xs = np.nonzero(drawn[y0:y1, x0:x1])
    real = (x0 + int(xs.min()), y0 + int(ys.min()), x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1)
    taken.append(box)
    edits.append({"what": "new wall with a door", "kind": "added", "box": real})

    # 3. shift a block of line-work a short distance
    s = int(0.08 * side)
    step = int(rng.integers(int(0.02 * side), int(0.03 * side) + 1))
    dx, dy = [(step, 0), (-step, 0), (0, step), (0, -step)][int(rng.integers(0, 4))]
    for _ in range(50):
        src = pick_box(rng, ink, s, taken, pad + step, want_ink=True)
        dst = (src[0] + dx, src[1] + dy, src[2] + dx, src[3] + dy)
        if 0 <= dst[0] and 0 <= dst[1] and dst[2] <= w and dst[3] <= h:
            break
    block = img[src[1]:src[3], src[0]:src[2]].copy()
    img[src[1]:src[3], src[0]:src[2]] = 0                    # cut ...
    target = img[dst[1]:dst[3], dst[0]:dst[2]]
    drawn_px = block[..., 3] > 0
    target[drawn_px] = block[drawn_px]                       # ... and paste (only the drawn pixels)
    taken += [src, dst]
    edits.append({"what": "block of line-work shifted", "kind": "moved", "box": src, "box_to": dst,
                  "shift_px": [dx, dy]})
    return img, edits


# ------------------------------------------------------------------------------------------------------------
# Main
# ------------------------------------------------------------------------------------------------------------
def main(count: int = COUNT) -> None:
    import fiftyone.utils.huggingface as fouh

    OUT.mkdir(exist_ok=True)
    dataset = fouh.load_from_hub(DATASET, max_samples=count, overwrite=True)
    pairs = []
    for i, sample in enumerate(dataset):
        src = Path(sample.filepath)
        name = src.stem
        rev_a_path, rev_b_path = OUT / f"{name}_revA.png", OUT / f"{name}_revB.png"
        shutil.copyfile(src, rev_a_path)                     # Rev A = the dataset file, unchanged
        rev_a = read_png(rev_a_path)
        if rev_a_path.stat().st_size > MAX_BYTES:            # keep the repo small; boxes are 0..1 anyway
            f = (MAX_BYTES / rev_a_path.stat().st_size) ** 0.5
            rev_a = cv2.resize(rev_a, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
            write_png(rev_a_path, rev_a)
        rev_b, edits = make_rev_b(rev_a, SEED + i)
        write_png(rev_b_path, rev_b)
        h, w = rev_a.shape[:2]
        recorded = []
        for e in edits:
            r = {"what": e["what"], "kind": e["kind"], "bbox": norm(e["box"], w, h)}
            if "box_to" in e:
                r["bbox_to"] = norm(e["box_to"], w, h)
                r["shift_px"] = e["shift_px"]
            recorded.append(r)
        pairs.append({"name": name, "source_file": src.name, "rev_a": rev_a_path.name, "rev_b": rev_b_path.name,
                      "size_px": [w, h], "seed": SEED + i, "edits": recorded})
        print(f"{name}: {w}x{h}, edits: " + ", ".join(f"{e['kind']} {e['bbox']}" for e in recorded))

    expected = {
        "dataset": DATASET,
        "source": "https://huggingface.co/datasets/Voxel51/FloorPlanCAD (original: https://floorplancad.github.io/)",
        "licence": "CC BY-NC 4.0 per the dataset card text (its metadata header says CC BY-SA 4.0); "
                   "attribution required, non-commercial use; Rev B images are modified",
        "citation": "Fan, Zhu, Li, Zhu, Tan. FloorPlanCAD: A Large-Scale CAD Drawing Dataset for Panoptic Symbol "
                    "Spotting. ICCV 2021.",
        "generated_by": "samples/fetch_floorplancad.py",
        "pairs": pairs,
    }
    (OUT / "expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    print(f"wrote {len(pairs)} pairs and expected.json to {OUT}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Fetch FloorPlanCAD drawings and make an edited Rev B of each.")
    ap.add_argument("--count", type=int, default=COUNT, help=f"how many drawings to fetch (default {COUNT})")
    main(ap.parse_args().count)
