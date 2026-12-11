# Architecture

How the Engineering Drawing Analyzer works, why it is built this way, and where its limits are.
For installing and running it, see [README.md](README.md).

## 1. Overview

```mermaid
flowchart LR
    B["Browser<br/>React + Vite<br/>canvas · 3D · tables"] -- "/api (JSON, images)" --> A["FastAPI<br/>app/main.py"]
    A -- "rows" --> DB[("SQLite (WAL)<br/>documents · sheets · rows<br/>jobs · diffs · corrections")]
    A -- "uploads" --> FS[("data/<br/>uploads · renders<br/>work/job_N/step.json · llm_cache")]
    W["Worker thread<br/>app/jobs.py"] -- "claims jobs,<br/>writes checkpoints" --> DB
    W --> FS
    W --> P["Pipeline<br/>ingest · ocr · titleblock · bom<br/>callouts · mesh · diff"]
    W -. "crops only,<br/>only if needed" .-> L["Vision LLM<br/>(optional)"]
```

In words:
1. The browser uploads a file. FastAPI stores it in `data/uploads/`, creates a `Document` row and a `Job` row
   (status `queued`), and answers **202** at once.
2. A **worker thread** (started in the FastAPI lifespan, or on its own with `python -m app.jobs`) claims the job.
   It runs the steps in order, writing each step's output to `data/work/job_<id>/<step>.json`.
   - drawings: `ingest → title_block → bom → callouts → ai_assist → persist`
   - meshes: `mesh → persist`
   - revision diffs: `metadata → visual → finalize`
3. `persist` writes the extracted rows (title block, BOM, callouts) to SQLite. Every row carries `sheet_index`,
   a normalised `bbox`, `confidence` and `source`.
4. The browser polls every 2 s while a job is busy, then shows the sheet image with boxes on top. Engineers
   correct values; each correction is an append-only `Correction` row.

SQLite runs in WAL mode, so the API can read while the worker writes.

| Module | Job |
|---|---|
| `pipeline/ingest.py` | Per-sheet words, phrases, line-work and ruling lines, plus display PNGs and high-DPI crops |
| `pipeline/ocr.py` | Tesseract on scans: line removal, tiling, rotated pass, table grid lines |
| `pipeline/textutils.py` | Shared word/phrase format, normalised boxes |
| `pipeline/titleblock.py` | Label dictionary → field values with format checks |
| `pipeline/bom.py` | Finds the parts-list header, columns and rows, and the parent/child hierarchy |
| `pipeline/callouts.py` | Regex classifiers for dimensions, tolerances, fits, GD&T, threads, finishes, notes |
| `pipeline/llm.py` | Optional vision LLM: cache → token bucket → backoff → `RateLimited` |
| `pipeline/mesh.py` | trimesh measurements for STL/OBJ/PLY |
| `pipeline/diff.py` | Rev A → Rev B comparison: metadata, vector, raster and mesh |

## 2. Programmatic first, AI only for gaps

The app is fully functional with **no API key**. The LLM is a fallback for specific fields that the programmatic
pipeline could not read well, and it only ever sees a **small high-DPI crop**, never a whole sheet.

| What | Programmatic method (always runs) | When the LLM is asked | What the LLM receives |
|---|---|---|---|
| Text, vector PDF/SVG | PyMuPDF `rawdict`: exact per-character boxes, rotation from `dir` | never | — |
| Text, scans | Tesseract (`--oem 1 --psm 11`) in full-resolution tiles, plus a 90° pass | never directly | — |
| Title-block fields | Label dictionary (exact + fuzzy match), inline `LABEL: value` and boxed cells, format check per field (date, scale, units…) | A **required field is missing or below 0.7 confidence** | One 300 DPI crop of the title-block area, plus the list of missing field names |
| BOM rows | Header detection, column bands from ruling lines and headers, child rows from `2.1`-style item numbers | An **OCR-read row below 0.7** confidence | One 300 DPI crop of that row |
| Callouts | Ordered regex classifiers; tolerances and fits parsed into numbers; critical = fit, GD&T or "CRITICAL" note | never | — |
| Geometry diff | Vector item matching, or pixel diff after alignment; KD-tree distances for meshes | never | — |
| Mesh properties | trimesh: size, volume, area, watertightness | never | — |

LLM answers are stored with `source="llm"`. A valid answer gets confidence 0.8; one that fails the field's format
check gets 0.5 and is marked for review. With no key, or if the provider rejects the key (401/403/404), the step
finishes as `skipped` or `unavailable` and the fields are marked **needs review** instead.

## 3. Resolution, tiling, cropping and rotated text

Small text (tolerances, notes) must survive, so nothing is read from a downscaled image.

- **Vector files** never go through pixels for reading. `page.get_text("rawdict")` gives every character's box
  in PDF points; characters are grouped into words and phrases with exact boxes. Each line's `dir` vector gives
  its rotation, so vertical dimension text (e.g. `80.00 ±0.10` at 90°) is read correctly.
- **Scans** are OCR'd **at full resolution in tiles** (`OCR_TILE_PX=2000`, `OCR_TILE_OVERLAP=200`).
  - Each tile owns a *core* (its area minus half of each shared overlap). A word is kept only from the tile whose
    core contains its centre, so words in an overlap are not counted twice and words on a tile edge are not lost.
  - Before OCR, long horizontal and vertical lines are found with a morphological opening and painted white.
    Table borders otherwise make Tesseract skip whole cells. The same line masks give the BOM its grid.
  - **Rotated text:** a second pass rotates the image 90° and maps boxes back. A rotated word is kept only if its
    box is clearly taller than wide, and it replaces the garbled sideways reading from the first pass.
- **Display images** are rendered at `DISPLAY_DPI=110`, capped at `MAX_DISPLAY_PX=6000` on the long side. They are
  only for the eyes; no extraction uses them.
- **Crops:** `ingest.crop_png()` re-renders one region at `CROP_DPI=300` (vector), or cuts it from the
  full-resolution original (image). Single-cell OCR re-reads (e.g. a lone quantity digit) and the LLM use it.
- **Transparent PNGs** are put onto white paper first (`ingest.flatten_alpha`).

## 4. Normalised coordinates

Every stored box is `bbox = [x0, y0, x1, y1]`, **normalised 0..1 with a top-left origin**:

1. The pipeline works in each sheet's **native units** with a top-left origin: PDF points for PDF/SVG (PyMuPDF
   already uses top-left), pixels for images.
2. `textutils.normalize_bbox(bbox, width, height)` divides by the sheet's native size and clamps to 0..1 before
   storing.
3. The browser draws boxes in an SVG whose `viewBox` is the display image's pixel size, so a box is drawn at
   `x0 × image_w`, `y0 × image_h`. The image and the SVG are scaled together by one CSS transform, so boxes stay
   on target at any zoom.

**Worked example:** an A3 landscape sheet is 1190.55 × 841.89 pt. A callout at `[595.3, 420.9, 654.8, 433.5]` pt
is stored as `[0.5, 0.5, 0.55, 0.515]`. The 110 DPI display PNG is 1819 × 1286 px, so the box is drawn at
`[909.5, 643, 1000.5, 662.3]` px, whatever the zoom.

The same normalised boxes are used for diff regions, for "zoom to this row", for crops (multiplied by the crop
DPI) and in `samples/expected.json`. A vector PDF and a 200 DPI scan of it therefore produce comparable boxes.

## 5. Diff engine (`pipeline/diff.py`)

A diff compares two **processed** documents (`POST /api/diffs`). It has three steps: `metadata`, `visual` and
`finalize`.

**Metadata:**
- **Title block:** compared field by field. A change is flagged `uncertain` when either side came from OCR or
  needs review.
- **BOM:** rows are paired by item number when their part numbers are compatible, otherwise by part number.
  Paired rows are compared field by field (qty 4 → 6, material changed); unpaired rows are added or removed.
  Values are compared after normalising case, spaces and punctuation, so `M6X20` = `M6 x 20`. Item numbers keep
  their dots, so `2.1` ≠ `21`.
- **Callouts and other text:**
  - same text in the same place (within 1% of the sheet) → unchanged;
  - same text elsewhere → **moved**;
  - same kind of callout within 6% → **modified** (`H7 → H8`; a critical one is called out in the summary);
  - the rest → added or removed.
  On OCR text, two strings with identical digits and ≥ 90% similarity count as the same, so OCR noise is not
  reported as a change. "Other text" (e.g. room names) is diffed only on vector sheets, outside title-block, BOM
  and callout boxes.

**Geometry, vector (both sides PDF/SVG with the same page size):**
- `ingest.vector_items()` lists every line, curve and filled shape. Each item gets a key (its shape, plus its
  position rounded to 1 pt). Items with equal keys cancel out as a multiset, so only the differences remain.
- A leftover A-item and B-item with the same shape within 6% of the diagonal are **moved** (hole 2 and hole 4 on
  the bracket).
- Collinear horizontal and vertical lines that only changed length are trimmed to the differing piece. Widening
  the plate therefore highlights the new 5 mm, not the whole edge.
- Leftover pieces are grouped into regions. Lines join only when their **endpoints** are close (within 1% of the
  diagonal); rectangles join by distance. Endpoint joining matters: a leader line that crosses an edge must not
  merge the slot, the chamfer and the edge into one giant box.
- A region is **added** (only B), **removed** (only A) or **modified** (both).

**Geometry, raster (scans, images, or a mix):**
- B is resized to A's size, then aligned by ECC (translation, estimated at 1/4 scale).
- Both are binarised with Otsu. A pixel counts as changed only if no ink is within a 5×5 neighbourhood on the
  other side; this tolerance absorbs antialiasing and scan jitter.
- Components ≥ 12 px are grouped into regions (union-find, 1% gap) and labelled added, removed or modified.

**Meshes:**
- Property deltas: size, volume and area.
- Surface points are sampled on both meshes. A point farther than 1% of the diagonal from the other mesh (cKDTree)
  is changed. Changed points are grouped into 3D boxes: added (in B only) and removed (in A only).

**Summary:** `summarize()` turns all of this into plain-English lines, critical changes first, e.g.
"Critical callout changed: 4X Ø12.00 H7 → 4X Ø12.00 H8" and "BOM item 3 (SC-M6): qty 4 → 6".

## 6. Fault tolerance

- **Checkpoints:** each step writes `data/work/job_<id>/<step>.json` to a temporary file, then renames it (never
  half-written), then appends the step name to `job.checkpoints`. Steps read their inputs from those files, so a
  retry or restart **skips finished steps**. A checkpoint whose file is missing is simply re-run.
- **Atomic claiming:** `UPDATE jobs SET status='running' WHERE id=? AND status IN ('queued','retry_wait')`. If two
  workers race, only the one that sees `rowcount == 1` runs the job.
- **Crash recovery:** on startup, jobs left `running` go back to `queued` and resume from their checkpoints.
- **Rate limits are not failures.** The LLM client tries, in order:
  1. a disk cache (same crop + prompt → no request);
  2. a token bucket (`LLM_RPM`);
  3. retries with exponential backoff and jitter, honouring `Retry-After`;
  4. if still throttled, it raises `RateLimited(retry_after)`.
  The runner then sets the job to `retry_wait` with `next_run_at`, **without** spending one of the job's attempts.
  A test rate-limits one job seven times in a row and it still finishes.
- **Real errors** count: `attempts += 1`, `retry_wait` after 10 s, 20 s, 40 s … (max 5 min), and `failed` after
  `JOB_MAX_ATTEMPTS`.
- **Bad credentials** (401/403/404) can't be fixed by waiting, so the LLM step stops at once. The job still
  finishes, and the fields it couldn't read are marked "needs review".
- **API guards:** reprocessing or deleting a document while its job runs gives 409; a diff of unfinished documents
  gives 409.

## 7. Audit trail

- `PATCH /api/{title_block|bom|callout}/{id}` and the add-field and delete-row endpoints write one **append-only**
  `Correction` row per changed field: who, when, entity type, `entity_key`, field, old value, new value, previous
  source, reason. Rows are never updated or deleted.
- The corrected row gets `source="manual"` and `confidence=1.0`.
- **`entity_key`** identifies the thing, not the database row: the title-block field name, the BOM item number,
  or the callout's sheet + text. **Reprocessing** rebuilds all extracted rows, then **replays** the document's
  corrections by `entity_key`. Edited values, deleted BOM rows and hand-added title fields all come back.
- Deleting a document keeps its corrections, so the history is never lost.
- The UI shows the trail on the document's **Audit** tab.

## 8. Honest limitations

**Dense blueprints:**
- **OCR on tiny or crowded text.** Tesseract reads best with letters about 20 px tall or more. A 2 mm letter is
  about 24 px at 300 DPI but only about 16 px at 200 DPI, so small print on low-DPI scans is borderline. Dense sheets with overlapping hatching, rotated labels at odd angles (only 0° and 90° are read),
  or handwriting will lose words. Missing title-block or BOM values become "needs review", and an LLM (if
  configured) gets a crop of them.
- **Regions merge in dense line-work.** Changes closer than about 1% of the diagonal become one region, so two
  nearby edits on a busy plan can show as one `modified` box.
- **Raster diffs can't say "moved".** Pixels can't tell "moved" from "removed here + added there".
- **Raster alignment is translation only.** A re-scan that is rotated or rescaled is not modelled and would show
  as change everywhere.
- **Leader lines on scans** join their blob to the edge they touch: on the bracket scan, the slot and the right
  edge become one region.
- **Layout heuristics.** Title-block labels come from a dictionary and BOMs need a recognisable header row. An
  unusual template or a BOM without ruling lines can be missed or mis-split; corrections fix it by hand.

**Other limits:**
- **Meshes:** nearby 3D changes merge into one box, and the sampling tolerance (1% of the diagonal) hides smaller
  changes.
- **PDF `/Rotate`** pages are not handled specially.
- **No authentication.** The user name is typed into the header and stored in the browser, so the audit trail
  records a self-declared name.
- **One SQLite database and one worker thread** (see scaling below).
- **The FloorPlanCAD drawings** have no title block or BOM; see the next section.

## 9. How to scale it

The design already separates the parts that need to scale:
- **Database:** move from SQLite to Postgres (SQLAlchemy 2 makes this mostly a `DATABASE_URL` change).
- **Workers:** run many `python -m app.jobs` processes, or containers. The atomic claim already makes it safe for
  several workers to share one queue.
- **Files:** move `data/` to object storage (S3, GCS). Checkpoints are small JSON files and work the same way.
- **Throughput:** split drawing jobs per sheet, so a 50-sheet set runs in parallel.
- **LLM budget:** move the token bucket to a shared store (e.g. Redis), so all workers respect one `LLM_RPM`.
- **Delivery:** serve display images from a CDN, and render the very large ones as tiles (deep zoom).

## 10. Deployment notes

- **Not serverless.** Vercel and Netlify functions can't run this backend: there is no Tesseract binary, execution
  time is short, nothing runs in the background, and there is no persistent disk for `data/` and SQLite. Only the
  static frontend could live there.
- **Use one container** on a host that runs Docker with a persistent volume: Render, Railway, Fly.io, or Hugging
  Face Spaces (Docker SDK).
  - The `Dockerfile` builds the frontend, then installs Python and `tesseract-ocr`. FastAPI serves both the API
    and the built frontend on port 8000.
  - Mount a volume at `/app/data`.
- **Settings** come from environment variables (see `.env.example`). Leave `LLM_PROVIDER=none` for a key-free
  deployment.
- **One instance only** while on SQLite. For more, switch to Postgres and run separate worker containers with
  `START_WORKER=0` on the API.
- **The free public demo (`render.yaml`):** Render's free tier has 512 MB, 0.1 CPU, and a disk that is wiped
  when the service sleeps.
  - The Dockerfile therefore processes every sample and its diffs **at build time** (`python -m app.demo
    --build`, into `/app/data`, the runtime path). It then closes SQLite cleanly (WAL checkpoint), so the
    finished database is part of the image and every wake starts with ready results.
  - The runtime seeder (`DEMO_MODE=1`) is an idempotent fallback that finds everything and queues nothing.
  - Measured locally, processing all samples peaked at about 255 MB (Python plus Tesseract). The idle server uses
    about 165 MB, so no low-memory settings are needed.
  - Demo mode also blocks deleting the samples (403), limits upload size (413) and uploads per IP (429), and
    never calls a live LLM unless `DEMO_ALLOW_LLM=1`.
  - `LLM_CACHE_ONLY=1` replays recorded answers (cache key = the crop's decoded pixels, so it matches across PNG
    encoders) and never touches the network.

## 11. Real drawings vs synthetic samples

The synthetic samples (`samples/generate_samples.py`) are built so that every expected answer is known. The
FloorPlanCAD drawings (`samples/floorplancad/`) are real CAD output, and they differ in ways that change what the
app can do with them.

| | Synthetic samples | FloorPlanCAD drawings |
|---|---|---|
| Title block | Yes (part no, rev, material, …) | **None**: cropped 20 m × 20 m blocks of a plan |
| BOM / schedule | Yes | **None** |
| Text | Clean, mostly horizontal, a readable size | Little text, often tiny or rotated room/dimension labels |
| Line-work | Sparse, a few dozen objects | **Dense**: walls, doors, furniture, hatching, dimension chains |
| Format | Vector PDF / SVG / 200 DPI scan | 1000×1000 PNG, thin coloured lines, **transparent background** |

**What this means for the results:**
- **Title block and BOM come back empty, by design.** Every required title field becomes an empty row marked
  "needs review". This is correct (the sheet has none), not a crash or a wrong value.
  - An engineer can fill the fields by hand; the audit trail records it.
  - With an LLM configured, `ai_assist` would ask about the missing fields using a crop of the bottom-right
    corner. On these sheets there is nothing to find, so the answer stays empty.
- **Callouts are rare and less reliable.** Tesseract struggles with the small, rotated labels, so expect few or no
  callouts. Pair `0000-0009` gives 0 callouts, 0 BOM rows and 7 empty title-block rows marked "needs review".
- **The raster diff works well.** All three edited pairs pass: every edit is found, with no false alarms. Two
  reasons:
  - Rev A and Rev B come from the same rendering, so ECC alignment finds ~0 px of shift, and the 5×5 tolerance
    absorbs antialiasing.
  - A real re-export or a re-scan would add a small shift, scale or rotation, and more noise. ECC handles the
    shift; rotation and scale are not modelled (translation only).
- **Changes in dense line-work merge more easily.** Changes closer than about 1% of the sheet diagonal are
  grouped into one region. On a busy plan, two nearby edits can therefore show as one `modified` region.
- **Partial changes look smaller than the edit.** An erased block in sparse line-work shows up as just the thin
  line pieces that were cut. A block shifted along long lines mostly lands on itself, so only the line ends
  change. The test therefore checks that every edit is overlapped by a region, not that the boxes are identical.
- **"Moved" is not detected on rasters.** Pixels can't tell "moved" from "removed here + added there", so on scans
  and images those show as `removed`/`added`/`modified`. The vector path does detect `moved`.
- **Transparency.** These PNGs hide black pixels behind a transparent background. Before this was handled, the app
  saw an almost black page. `ingest.flatten_alpha` now puts every transparent image onto white paper before OCR,
  display and diff.
