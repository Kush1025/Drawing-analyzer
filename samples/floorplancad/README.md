# FloorPlanCAD samples (real public data)

Three real architectural drawings from the **FloorPlanCAD** dataset, each with a **Rev A** (the original) and a
**Rev B** (our edited copy). They test the raster revision diff on real line-work. The test is in
`backend/tests/test_public_samples.py`.

| File | What it is |
|---|---|
| `<name>_revA.png` | The dataset image, **unchanged** (byte-for-byte copy) |
| `<name>_revB.png` | Rev A plus 3 deterministic edits: **modified** from the original |
| `expected.json` | The box (0..1, top-left origin) of every edit, the seed, the source and the licence |

The names `0000-0003`, `0000-0009` and `0000-0044` are the dataset's own file names.

## Source and attribution
- **Dataset:** FloorPlanCAD. Z. Fan, L. Zhu, H. Li, S. Zhu, P. Tan, *"FloorPlanCAD: A Large-Scale CAD Drawing
  Dataset for Panoptic Symbol Spotting"*, ICCV 2021. https://floorplancad.github.io/
- **Copy used:** the Voxel51 conversion on Hugging Face: https://huggingface.co/datasets/Voxel51/FloorPlanCAD
  (test split, first 3 samples).

## Licence
The dataset card is inconsistent:
- its text says **Creative Commons Attribution-NonCommercial 4.0** (CC BY-NC 4.0), the original FloorPlanCAD
  licence;
- its metadata header says CC BY-SA 4.0.

We follow the stricter reading, CC BY-NC 4.0:
- the images are credited above;
- they are used only for this non-commercial take-home project;
- **the Rev B files are modified versions** (edits described below).

Redistributing them with attribution is allowed, so they are committed here. If you reuse them, keep this notice
and the non-commercial condition.

## How Rev B is made
`samples/fetch_floorplancad.py` (setup instructions in its docstring; `--count N` fetches N drawings
instead of the default 3) applies three edits with a fixed seed per
drawing, so every run produces identical files:
1. **erase:** one block of line-work is removed (made transparent);
2. **add:** a new wall (a thick line) and a door (its leaf and a quarter-circle swing) are drawn in an empty area;
3. **shift:** one block of line-work is cut and pasted 2–3% of the image away.

The edits never overlap, and each one's box is recorded in `expected.json`.

## Notes
- The images are 1000×1000 PNGs with a **transparent background**. The app flattens transparency onto white when
  it reads an image (`ingest.flatten_alpha`), the way the drawing would look printed.
- The test checks two things: every recorded edit overlaps a detected diff region, and every detected region
  overlaps an edit (no false alarms). If these files are missing it skips, so the main suite runs offline.
