# Engineering Drawing Analyzer

*(The full README, covering setup, running and usage, is written in Phase 11. This section documents the sample
data.)*

## Sample data

### Synthetic samples (`samples/`)
`python samples/generate_samples.py` writes a matched Rev A / Rev B for every input format:
- the bracket as a vector PDF (2 sheets) and as a 200 DPI scan (PNG);
- a floor plan as an SVG;
- a block as an STL mesh.

It also writes `samples/expected.json` with every value and change the app should find. These samples are
designed so that the expected answer is known exactly. Most tests use them.

### Real public data: FloorPlanCAD (`samples/floorplancad/`)
Three real architectural drawings from **FloorPlanCAD** (Fan et al., ICCV 2021, https://floorplancad.github.io/),
taken from the Voxel51 copy on Hugging Face (https://huggingface.co/datasets/Voxel51/FloorPlanCAD).
- **Rev A** is the original image.
- **Rev B** is our copy with three known edits: an erased block, a new wall with a door, and a shifted block.
  Their boxes are recorded in `samples/floorplancad/expected.json`.

**Licence and attribution:**
- The dataset card says CC BY-NC 4.0 in its text (and CC BY-SA 4.0 in its metadata); we follow the stricter
  reading: attribution, non-commercial use.
- The Rev B images are modified versions.
- Redistribution with attribution is allowed, so the 6 PNGs are committed.
- Details are in [samples/floorplancad/README.md](samples/floorplancad/README.md).

**Fetching them again** (optional, the files are already in the repo). fiftyone is large, so it gets its own venv:
```
python -m venv samples/.venv-fetch
samples\.venv-fetch\Scripts\pip install fiftyone huggingface_hub opencv-python-headless numpy
samples\.venv-fetch\Scripts\python samples/fetch_floorplancad.py
```
The script is deterministic: a rerun gives byte-identical files.

`backend/tests/test_public_samples.py` runs the raster diff on each pair. It checks that every edit is found and
that there are no false alarms. If the files are missing, that test is skipped, so `pytest` still runs offline.
