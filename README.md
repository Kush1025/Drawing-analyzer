# Engineering Drawing Analyzer

Upload engineering drawings (vector PDF incl. multi-sheet, SVG, scanned PNG/JPG/TIFF) or 3D meshes (STL/OBJ/PLY).
The app extracts the manufacturing metadata, shows where every value came from on a pan-and-zoom canvas, lets
engineers correct anything with a full audit trail, and compares two revisions.

- **Title block:** part number, revision, material, scale, units, author, date, title and sheet.
- **BOM:** item, part number, name, qty and material, with the parent/child hierarchy (`2.1` is a child of `2`).
  Rows are stored in the database and searchable across documents.
- **Callouts:** dimensions, ± and +x/−y tolerances, ISO fits (H7), GD&T frames, threads, surface finish and notes.
  Critical ones are flagged.
- **Revision diff (Rev A → Rev B):** title-block, BOM and callout changes, plus geometry regions marked
  added / removed / moved / modified. Meshes get a 3D diff.
- **Traceability:** every value has a sheet, a box, a confidence and a source (`vector`, `ocr`, `llm`, `manual`).
- **Works with no API key.** Extraction is programmatic (PyMuPDF, Tesseract, regex, geometry). An optional vision
  LLM is only asked about missing or low-confidence fields, and only sees a small crop.
- **Async, checkpointed jobs:** upload returns at once; rate limits pause a job instead of failing it.

How it works and why: **[ARCHITECTURE.md](ARCHITECTURE.md)**.

## Live demo

**https://drawing-analyzer-demo.onrender.com/** (free tier: if it has been idle, the first load takes about a minute)

**Click these first:**
1. **Library → Comparisons → `bracket_revA.pdf → bracket_revB.pdf`** (already computed). It shows the critical fit change `H7 → H8`, BOM item 3 qty 4 → 6, the new slot in green (Overlay
   mode) and holes 2 and 4 moved in blue.
2. **`bracket_revA_scan.png`:** the same drawing as a 200 DPI scan, read by OCR. Uncertain values are marked for
   review.
3. **Correct a value:** type your name in the header, click any value, save with a reason, then open the
   **Audit** tab.
4. **The 3D block diff:** Rev B inside a ghost of Rev A, with boxes on the added material.

**Honest limits of the free demo:**
- **Cold start:** the free server sleeps after 15 minutes without visitors. The first request then takes about
  a minute while it wakes.
- **Nothing is reprocessed after a wake.** All samples, scans included, and their diffs were processed when the
  Docker image was built (`python -m app.demo --build`), so they are ready the moment the server is up.
- **Your changes don't last:** uploads, corrections and new comparisons are wiped whenever the server sleeps or
  redeploys.
- **Your own uploads are slow** on 0.1 CPU. A vector PDF takes seconds, but a scan needs OCR: about 20 s on a
  laptop, so expect several minutes there.
- **Limits:** uploads up to 15 MB and 10 per hour per visitor. The sample documents can't be deleted (your own
  uploads can).
- **AI:** off. No key is stored on the server, and visitor uploads never reach an LLM. Once real answers are
  recorded in `samples/llm_cache_seed/`, the demo replays them; this line will then read: "AI results replayed
  from a cached real Gemini call made on <date>." See
  [samples/llm_cache_seed/README.md](samples/llm_cache_seed/README.md).

**Deploy your own:** `render.yaml` is a Render Blueprint (free web service, Docker). In the Render dashboard
choose **New → Blueprint** and pick this repository.

## Install (Windows)

You need **Python 3.11+**, **Node 18+** and **Tesseract 5**.

1. **Tesseract:** install it with the UB Mannheim installer (https://github.com/UB-Mannheim/tesseract/wiki), then
   check it in a new terminal:
   ```powershell
   tesseract --version
   ```
   If it isn't on PATH, point the app at it instead:
   ```powershell
   $env:TESSERACT_CMD = "C:\Program Files\Tesseract-OCR\tesseract.exe"
   ```
2. **Backend:**
   ```powershell
   cd backend
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
3. **Frontend:**
   ```powershell
   cd frontend
   npm install
   ```
   `package.json` replaces Rollup's native binary with its WebAssembly build
   (`"overrides": { "rollup": "npm:@rollup/wasm-node@^4.24.0" }`), because the native one fails to load on some
   Windows machines. If you change that line, delete `node_modules` and `package-lock.json`, then reinstall.
4. **Sample files** are already in `samples/`. To regenerate them: `python samples/generate_samples.py`.

macOS/Linux work the same way: use `source .venv/bin/activate`, and install Tesseract with `brew` or `apt`.

## Run

**Development (two terminals):**
```powershell
# terminal 1: API + background worker on http://localhost:8000
cd backend; .venv\Scripts\activate
uvicorn app.main:app --reload --port 8000

# terminal 2: frontend on http://localhost:5173 (proxies /api to port 8000)
cd frontend
npm run dev
```
Open **http://localhost:5173**.

**One server:** run `npm run build` in `frontend/`, then start uvicorn as above and open
http://localhost:8000. FastAPI serves the built frontend from `frontend/dist`.

**Docker:**
```bash
docker compose up --build      # then open http://localhost:8000
```
This uses the multi-stage `Dockerfile` (Node build, then Python + Tesseract) and keeps uploads and the database
in a named volume. The Docker setup is **verified by CI**: on every push, `.github/workflows/ci.yml` builds the
image, starts the container, checks `/api/health`, the served frontend and Tesseract inside it. (It was not run on
the Windows development machine, which has no Docker.)

The worker can also run on its own, e.g. with the API started with `START_WORKER=0`:
`python -m app.jobs` (from `backend/`).

## Demo walkthrough

Upload the sample pairs on the **Library** page by dropping them onto the upload area:
- `samples/bracket_revA.pdf` + `bracket_revB.pdf`
- `bracket_revA_scan.png` + `bracket_revB_scan.png`
- `floorplan_revA.svg` + `floorplan_revB.svg`
- `block_revA.stl` + `block_revB.stl`
- `samples/floorplancad/0000-0009_revA.png` + `_revB.png`

Each upload goes queued → processing → **done** without reloading the page. Files are grouped by part (e.g.
"bracket") and sorted by revision. Type your name in the header first: it is stamped on every correction.

1. **A drawing (`bracket_revA.pdf`).**
   - Scroll to zoom and drag to pan. Purple boxes are the title block, teal the BOM, blue the callouts.
   - **Title block:** BRK-100, Rev A, AL 6061-T6, each a green ~95% `vector` badge.
   - **BOM:** items 2.1 and 2.2 are indented under item 2.
   - **Callouts:** `4X Ø12.00 H7` is marked critical, and the rotated `80.00 ±0.10` is found.
   - Click a row to zoom to its box; click a box to highlight its row. **Sheet 2** has its own callouts.
2. **Correct a value.**
   - Click item 3's qty, type a new value and a reason, and press Enter. The row becomes `manual` at 100%.
   - The **Audit** tab shows who, when, old → new, the previous source and the reason.
   - **Reprocess** re-runs extraction, and your correction is re-applied.
3. **A scan (`bracket_revA_scan.png`).** The rows show `ocr` badges. Uncertain fields are red and marked
   **review**; tick **Needs review only** to see just those.
4. **Compare.**
   - Tick the two bracket PDFs in the Library and press **Compare**. The summary lists revision A → B, item 3 qty
     4 → 6, the **critical** change `H7 → H8`, item 5 added and item 2.2 removed.
   - **Overlay** mode tints Rev A under Rev B. The slot is green (added), holes 2 and 4 are blue (moved, old place
     dashed), and the chamfers and right edge are red or amber.
   - Click any change to jump to it.
   - Try the scans (changes marked *uncertain*), the floor plans (BEDROOM → STUDY, the wall moved, a new door) and
     FloorPlanCAD (3 real-line-work regions).
5. **3D.** Open `block_revB.stl` to rotate it and see its properties (100 × 60 × 45).
   - Comparing the blocks shows Rev B inside a grey outline of Rev A, with 3D boxes for the added material.
   - The property table shows Z +25 and volume +64,704.8.
6. **BOM search** (header link).
   - Min qty **6** lists items 3 and 4 of Rev B.
   - Material **4140** finds item 2.1.
   - Click a result to jump to that row on its drawing.

## Tests

```powershell
cd backend; .venv\Scripts\activate
pytest -q          # 49 tests, about 50 s
```

- `test_extraction.py`: title block (PDF, SVG and scan), BOM rows and hierarchy, callouts incl. the rotated text
  and the GD&T frame, every row traceable, mesh properties, BOM query, corrections, audit trail and
  reprocess-replay, and API rules.
- `test_diff_and_jobs.py`: rate limits wait and resume from checkpoints, real errors count until failed, crash
  recovery and atomic claiming, the no-LLM path, and diffs of every sample pair against `samples/expected.json`
  (incl. a vector PDF against a scan, and meshes).
- `test_public_samples.py`: the raster diff finds every known edit in the FloorPlanCAD pairs with no false alarms.
  It skips itself if those files are missing.

All tests run offline, with no API key, and use a temporary data folder.

## Enabling AI (optional)

Set three variables before starting the backend (PowerShell shown; Docker reads them from `.env`):
```powershell
$env:LLM_PROVIDER = "gemini"          # gemini | openrouter | groq
$env:LLM_API_KEY  = "<your key>"
$env:LLM_MODEL    = "gemini-2.0-flash" # any vision-capable model of that provider
$env:LLM_RPM      = "10"               # requests per minute you are allowed
```
The header pill turns to **AI: on**.
- **What is sent:** for a drawing whose required title-block field is missing or below 0.7 confidence, one
  300 DPI crop of the title block plus the names of the missing fields. For each OCR BOM row below 0.7, one crop
  of that row. Never a whole sheet, never callouts.
- **Caching:** answers are cached in `data/llm_cache/`, so reprocessing costs nothing.
- **Rate limits** pause the job (`retry_wait`) instead of failing it.
- **A bad key or model** (401/403/404) leaves the fields marked "needs review".

## Configuration

Every setting is an environment variable with a default; see `backend/app/config.py` and `.env.example`.

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` | Uploads, rendered sheets, job checkpoints, LLM cache, SQLite file |
| `DATABASE_URL` | `sqlite:///<DATA_DIR>/app.db` | SQLAlchemy URL |
| `DISPLAY_DPI` | 110 | DPI of the sheet image shown in the browser |
| `MAX_DISPLAY_PX` | 6000 | Cap on the display image's long side |
| `CROP_DPI` | 300 | DPI of region crops (OCR re-reads, LLM) |
| `OCR_TILE_PX` / `OCR_TILE_OVERLAP` | 2000 / 200 | OCR tile size and overlap in pixels |
| `TESSERACT_CMD` | (PATH) | Full path to `tesseract.exe` if it isn't on PATH |
| `LLM_PROVIDER` | `none` | `none`, `gemini`, `openrouter` or `groq` |
| `LLM_API_KEY` / `LLM_MODEL` | empty | Both needed to enable the LLM |
| `LLM_RPM` | 10 | Requests per minute (token bucket) |
| `LLM_MAX_RETRIES` | 4 | Retries on 429/5xx before pausing the job |
| `JOB_MAX_ATTEMPTS` | 6 | Real errors allowed before a job fails |
| `START_WORKER` | 1 | Start the worker thread inside the API process |
| `LLM_CACHE_ONLY` | 0 | Answer only from recorded answers in `data/llm_cache`, never the network (no key needed) |
| `DEMO_MODE` | 0 | Public demo: banner, samples can't be deleted, upload limits, no live LLM unless allowed |
| `DEMO_INCLUDE_SCANS` / `DEMO_ALLOW_LLM` | 0 / 0 | Demo: also seed the scans / allow a real LLM |
| `MAX_UPLOAD_MB` / `UPLOAD_RATE_PER_HOUR` | 15 / 10 | Demo only: upload size (413) and uploads per IP per hour (429) |

## Project map

```
backend/
  app/
    config.py        settings from environment variables
    db.py            SQLAlchemy engine, SQLite WAL mode, sessions
    models.py        Document, Sheet, TitleBlockField, BomItem, Callout, Job, Diff, Correction
    jobs.py          checkpointed job runner, worker thread, step functions (incl. ai_assist)
    main.py          FastAPI: upload, documents, corrections, BOM query, diffs, frontend serving
    demo.py          public demo: seeds the samples + diffs (at image build time), idempotent
    pipeline/
      textutils.py   word/phrase format, normalised bboxes
      ingest.py      vector text/paths (PyMuPDF), image pages, display PNGs, high-DPI crops
      ocr.py         Tesseract: line removal, tiling, rotated pass, table grid lines
      titleblock.py  title-block fields
      bom.py         parts list and hierarchy
      callouts.py    dimension / tolerance / fit / GD&T / thread / finish / note classifiers
      llm.py         optional vision LLM: cache, token bucket, backoff, RateLimited
      mesh.py        STL/OBJ/PLY properties
      diff.py        revision diff: metadata, vector, raster, mesh
  tests/             pytest suite (conftest.py, test_extraction.py, test_diff_and_jobs.py, test_public_samples.py)
  requirements.txt
frontend/
  src/
    main.jsx         hash routing, header (AI status, user name)
    api.js           fetch wrapper for /api
    styles.css       the one stylesheet
    components/      Library, DocumentView, DiffView, DrawingCanvas, EditableCell, MeshViewer, BomSearch
  vite.config.js     dev server + /api proxy
samples/
  generate_samples.py   synthetic Rev A/B pairs + expected.json (ground truth)
  fetch_floorplancad.py real FloorPlanCAD drawings + edited Rev B
  floorplancad/         the 3 real pairs, their expected.json and licence notes
Dockerfile  docker-compose.yml  render.yaml  .env.example  .github/workflows/ci.yml
README.md  ARCHITECTURE.md  CLAUDE.md
```

## Requirement → file checklist

| Requirement | Where | Proven by |
|---|---|---|
| Upload PDF (multi-sheet), SVG, PNG/JPG/TIFF, STL/OBJ | `main.py` `POST /api/documents`, `pipeline/ingest.py`, `pipeline/mesh.py` | `test_document_endpoints`, `test_upload_rejects_unknown_type`, `conftest.py` uploads every sample |
| Keep small-font detail on large drawings | `ocr.py` full-res tiles, `ingest.crop_png` 300 DPI | `test_title_block_scan`, `test_callouts_present` |
| Rotated text | `ingest.py` (`dir`), `ocr.py` rotated pass | `test_rotated_text_and_gdt_frame` |
| Title-block fields | `pipeline/titleblock.py` | `test_title_block_vector_pdf`, `_svg`, `_scan` |
| BOM rows + parent/child, queryable | `pipeline/bom.py`, `models.BomItem`, `GET /api/bom` | `test_bom_rows`, `test_bom_query`, `test_item_no_change_recomputes_hierarchy` |
| Callouts: tolerances, fits, GD&T, threads, finish, notes; critical flag | `pipeline/callouts.py` | `test_callouts_present`, `test_rotated_text_and_gdt_frame`, `test_no_callouts_on_floor_plan` |
| sheet_index + normalised bbox + confidence + source on every row | `textutils.normalize_bbox`, `jobs.step_persist` | `test_every_row_is_traceable` |
| Hybrid: LLM only for gaps, crops only, works with no key | `jobs.step_ai_assist`, `pipeline/llm.py` | `test_no_llm_marks_fields_for_review`, crop-size assertion in `test_rate_limit_waits_and_resumes_from_checkpoints` |
| Async + checkpointed jobs, skip finished steps | `jobs.py` | `test_rate_limit_waits_and_resumes_from_checkpoints`, `test_diff_job_is_checkpointed`, `test_recover_stale_and_atomic_claim` |
| Rate limits: cache, token bucket, backoff, Retry-After, `retry_wait` | `pipeline/llm.py`, `jobs.run_job` | `test_rate_limited_seven_times_still_done`, `test_real_errors_count_until_failed` |
| Revision diff: title block, BOM, callouts | `pipeline/diff.py`, `jobs.step_diff_metadata` | `test_diff_bracket_pdf`, `test_diff_scans`, `test_diff_floorplan`, `test_ocr_noise_is_not_a_change` |
| Revision diff: geometry regions added/removed/moved/modified | `diff.vector_sheet_diff`, `diff.raster_sheet_diff` | `test_diff_bracket_pdf`, `test_diff_vector_pdf_against_scan`, `test_raster_diff_finds_every_edit` |
| 3D mesh diff | `diff.mesh_property_deltas`, `diff.mesh_surface_diff` | `test_diff_meshes` |
| Pan-and-zoom canvas with interactive overlays; 3D viewport | `DrawingCanvas.jsx`, `DocumentView.jsx`, `DiffView.jsx`, `MeshViewer.jsx` | manual walkthrough above |
| Corrections with an append-only audit trail | `main.py` PATCH / add / delete endpoints, `models.Correction`, `EditableCell.jsx` | `test_correction_creates_audit_row`, `test_corrections_survive_reprocess`, `test_delete_keeps_audit_rows`, `test_add_field_rules` |
| Real public sample data | `samples/fetch_floorplancad.py`, `samples/floorplancad/` | `test_raster_diff_finds_every_edit`, `test_transparent_png_reads_as_white_paper` |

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
