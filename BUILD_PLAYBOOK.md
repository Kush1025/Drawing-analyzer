# Build Playbook: the Drawing Analyzer from scratch with Claude Code

How to use this: do the phases **in order**. Each phase has a prompt to paste into Claude Code, followed by a
**Check it yourself** list. Don't move on until the checks pass. Commit after every phase, so you can always go back.

---

## Phase 0: Set up your machine (about 20 min, no Claude Code yet)

1. **Install the tools**
   - Python 3.11+ (python.org; tick "Add python.exe to PATH")
   - Node.js 20+ (nodejs.org)
   - Git for Windows (git-scm.com/downloads/win). Claude Code uses its Bash shell on Windows.
   - Tesseract OCR: the installer from github.com/UB-Mannheim/tesseract/wiki. Then add
     `C:\Program Files\Tesseract-OCR` to PATH.
   - Microsoft Visual C++ Redistributable x64: https://aka.ms/vs/17/release/vc_redist.x64.exe
   - Check each one in a **new** terminal: `python --version`, `node --version`, `git --version`, `tesseract --version`

2. **Install Claude Code** (PowerShell):
   ```powershell
   irm https://claude.ai/install.ps1 | iex
   ```
   Open a new terminal and run `claude --version`. You need a paid Claude plan or an Anthropic Console account to log in.

3. **Create the project**
   ```powershell
   mkdir C:\Users\Kush\Documents\drawing-analyzer-v2
   cd C:\Users\Kush\Documents\drawing-analyzer-v2
   git init
   ```
   Copy `CLAUDE.md` (from this kit) into this folder. Then start Claude Code:
   ```powershell
   claude
   ```
   Log in when it asks.

### How to work with Claude Code (read once)
- **Plan mode**: press `Shift+Tab` until it says *plan mode*. Claude then plans without editing files. Use it at the
  start of every phase, approve the plan, then let it build.
- **`/clear`** between phases starts a fresh conversation. CLAUDE.md is re-read every time, so no context is lost, and
  sessions stay fast and focused.
- It asks permission before editing files or running commands. Read what it wants to run, then approve.
- If something breaks, paste the **full error** and say: *"Explain the cause in simple words, then fix it."*
- To understand any file: *"Explain backend/app/pipeline/bom.py to me like I'm new to Python."*
- Commit after each phase: *"Commit this phase with a good message."*

---

## Phase 1: Skeleton, config, database models

**Paste:**
> Read CLAUDE.md. Phase 1: create the project skeleton.
> - `backend/requirements.txt`, a venv setup note, `backend/app/config.py` (all settings from env vars with defaults:
>   DATA_DIR, DATABASE_URL, DISPLAY_DPI=110, CROP_DPI=300, MAX_DISPLAY_PX=6000, OCR_TILE_PX=2000, OCR_TILE_OVERLAP=200,
>   LLM_PROVIDER=none, LLM_API_KEY, LLM_MODEL, LLM_RPM=10, LLM_MAX_RETRIES=4, JOB_MAX_ATTEMPTS=6, START_WORKER=1;
>   create data/uploads, data/renders, data/work, data/llm_cache).
> - `db.py`: SQLAlchemy engine, SQLite with WAL + foreign keys pragmas, SessionLocal, Base, get_db, init_db.
> - `models.py` with tables: documents (filename, stored_path, kind pdf|svg|image|mesh, part_group, revision_label,
>   sha256, status, page_count, meta JSON), sheets (document_id, index, width, height in native units, image_path,
>   image_w, image_h, text_source vector|ocr), title_block_fields, bom_items (incl. parent_item_no, level),
>   callouts (kind, text, nominal, tol_plus, tol_minus, critical), corrections (audit), jobs (kind extract|diff,
>   status queued|running|retry_wait|done|failed, current_step, checkpoints JSON list, attempts, next_run_at,
>   error, log JSON), diffs (doc_a_id, doc_b_id, status, result JSON).
>   Every extracted table has sheet_index, bbox JSON, confidence, source.
> - A minimal `main.py` with `GET /api/health`.
> Set up the venv, install, start the server and call /api/health to prove it works.

**Check it yourself:** http://localhost:8000/docs opens, and `/api/health` returns `{"ok": true}`.

---

## Phase 2: Sample test pack (Rev A / Rev B) + ground truth

Build the test data **before** the extractor, so you always have a known right answer to test against.

**Paste:**
> Phase 2: write `samples/generate_samples.py` using reportlab, PyMuPDF, OpenCV and trimesh. It must create:
> 1. `bracket_revA.pdf` / `bracket_revB.pdf`: A3 landscape, 2 sheets. Sheet 1: front view with 4 holes, a dimension
>    `120.00 ±0.10`, a **vertical rotated** dimension `80.00 ±0.10`, `4X Ø12.00 H7`, `R5.00 TYP`,
>    `THICKNESS 6.35 +0.05/-0.00`, a GD&T frame drawn as separate boxed cells `POS | Ø0.20 M | A | B`, a NOTES block,
>    a ruled BOM table (ITEM, PART NO., DESCRIPTION, QTY, MATERIAL) with items 1, 2, 2.1, 2.2, 3, 4, and a ruled title
>    block (small label in each cell corner, big value below: TITLE, PART NO., REV, SHEET, MATERIAL, SCALE, UNITS,
>    DRAWN BY, DATE). Sheet 2: a detail view with `Ø24.00 +0.02/-0.00`, `M6X1.0 - 6H THRU`, `FLATNESS 0.05` and the
>    same title block.
>    Rev B changes: REV B, new date, length 125, H7→H8, second hole moved, new slot with a `SLOT 25.00 X 10.00 ±0.05`
>    label, chamfer removed, BOM item 2.1 material STEEL 1045→STEEL 4140, item 2.2 removed, items 3 and 4 qty 4→6,
>    new item 5 NT-M6 NYLOC NUT M6 qty 2, new note 5.
> 2. `bracket_revA_scan.png` / `_revB_scan.png`: sheet 1 rasterised at 200 DPI with noise + blur (a fake scan).
> 3. `floorplan_revA.svg` / `_revB.svg`: walls, door arcs, windows, room labels, a door/window schedule table
>    (ITEM, DESCRIPTION, QTY, MATERIAL) and a `LABEL: VALUE` style title block. Rev B: a wall moved, a door added,
>    a room renamed, D2 qty 2→3, W1 material UPVC→ALUMINIUM, REV and DATE changed.
> 4. `block_revA.stl` (100×60×20 box) and `block_revB.stl` (taller box + a cylinder boss).
> 5. `expected.json` with the ground truth the tests will check (title-block values, BOM rows, key callouts,
>    expected diff results).
> Run it, then open the PDF and SVG so I can look at them.

**Check it yourself:** open the PDFs and PNGs and compare Rev A and Rev B by eye. Read `expected.json`; this is your
definition of "correct".

---

## Phase 3: Ingest, the first half of hybrid processing

**Paste:**
> Phase 3: `pipeline/textutils.py` and `pipeline/ingest.py`.
> - Define a word `{text, bbox, rot, conf}` and a segment (a phrase: words on one line with no big gap) as plain dicts.
> - Vector PDF/SVG (PyMuPDF opens both): read `page.get_text("dict")`; use each line's `dir` vector to detect rotated
>   text (rot=90); split spans into words; split lines into segments on gaps > 1.6× font size. Extract line-work from
>   `page.get_drawings()` as primitives `{bbox, shape}` where shape = hash of item coordinates relative to the bbox
>   (translation-invariant, for the diff later). Extract straight horizontal/vertical ruling lines (for table columns).
>   Render a display PNG per sheet.
> - If a PDF page has <5 words but contains images, it's a scan → OCR route.
> - Save everything per sheet to `data/renders/<doc_id>/sheet_<i>.json` + `.png`.
> - Add `crop_png(doc, sheet, bbox, dpi=300)` that re-renders just a region at high DPI.
> Write a quick script that ingests the bracket PDF and prints all segments; show me the rotated one.

**Check it yourself:** the output contains `('80.00 ±0.10', 90)`, the rotated text.

---

## Phase 4: OCR for scans

**Paste:**
> Phase 4: `pipeline/ocr.py` for raster drawings.
> - Tesseract with `--oem 1 --psm 11` (sparse text) on overlapping tiles (OCR_TILE_PX, OCR_TILE_OVERLAP) at full
>   resolution. De-duplicate: keep a word only in the tile whose core (tile minus half the overlap) contains its centre.
> - Preprocess: median blur, Otsu, then ERASE long horizontal/vertical lines with morphological opening (grid lines
>   make Tesseract skip table cells).
> - Second pass on the image rotated 90° to catch vertical text; map the boxes back.
> - Fix common OCR errors (£→±, @digit→Ø).
> - `ocr_cell(png)`: single-cell OCR with psm 7, upscaled 2×, for re-reading table cells.
> - In ingest, route images through this and also detect grid lines in the image (morphology).
> Ingest `bracket_revA_scan.png` and print the segments. Tell me what OCR got wrong.

**Check it yourself:** you can read the title block values and most BOM rows in the output. Some missing digits are
fine here; Phase 6 recovers them.

---

## Phase 5: Title block parser

**Paste:**
> Phase 5: `pipeline/titleblock.py`.
> - Label dictionary per field (e.g. part_number: PART NO, PART NUMBER, DWG NO…; author: DRAWN BY, DRAWN…).
>   Exact match first, then fuzzy (difflib ≥ 0.8) so OCR typos like "ORAWN BY" still match.
> - Support inline `LABEL: value` (several per segment) and boxed cells (value to the right OR just below the label).
> - When a label appears several times (MATERIAL is also a BOM header), prefer the hit closest to the cluster of other
>   title-block labels, nudged to the bottom-right corner and to sheet 0. Accept an `exclude_boxes` arg to ignore
>   BOM header cells.
> - Validate formats (rev, scale `1:2`, units, date, part number) → confidence 0.95 if valid, 0.55 if not; multiply by
>   OCR confidence.
> - `needs_ai(fields)` lists required fields missing or < 0.7 confidence.
> Test it on all three samples and print a table of field / value / confidence.

**Check it yourself:** the bracket PDF and the floor plan match `expected.json`, and the floor plan's material is NOT
"SOLID OAK".

---

## Phase 6: BOM parser

**Paste:**
> Phase 6: `pipeline/bom.py`.
> - Find header rows: a text row with ≥3 known column names incl. QTY or ITEM (fuzzy match).
> - Column boundaries: use vertical ruling lines that sit between header i-1's right edge and header i's left edge;
>   otherwise header left edge minus a margin. Grid lines that make a column with no recognised header → `extra_N`
>   columns; an extra column whose cells are mostly small integers becomes QTY.
> - Walk rows away from the header (down, or up for BOMs stacked above the title block) while rows have an item
>   number; a row with only a description is a wrapped line of the previous row; stop on big gaps.
> - Hierarchy from numbering: "2.1" → parent "2", level 1.
> - For scans, re-OCR empty/suspicious cells with `ocr_cell` (this recovers lone qty digits).
> Print the BOM for the PDF, the SVG schedule and the scan.

**Check it yourself:** the PDF gives 6 rows with 2.1 and 2.2 under 2, the floor plan gives 3 rows, and the scan gives
6 rows with quantities.

---

## Phase 7: Callouts & tolerances

**Paste:**
> Phase 7: `pipeline/callouts.py`. Regex classifiers for: ± tolerance, bilateral +a/-b, ISO fit (Ø12 H7), plain
> dimension (incl. `4X`, R, Ø, TYP), angle, thread (M6X1.0, UNC), surface finish (Ra), numbered notes (skip the bare
> "NOTES:" heading), GD&T (a symbol, or a characteristic like POS/FLATNESS that stands alone or is followed by a
> tolerance; "FLAT WASHER" must NOT match). Stitch GD&T frame cells on the same baseline into "POS | Ø0.20 M | A | B".
> Parse nominal / tol_plus / tol_minus. Mark critical: fits, GD&T, notes containing CRITICAL/CTQ.
> Skip anything inside the BOM or title-block area (passed as exclude boxes). Print results for the bracket.

**Check it yourself:** no BOM numbers ("1", "2.1") appear in the callouts, and the GD&T frame shows tol 0.2.

---

## Phase 8: Job runner, AI assist, API, and the automated tests

This is the biggest phase. It's fine to split it across two sessions (8a: jobs + LLM, 8b: API + tests).

**Paste (8a):**
> Phase 8a: `pipeline/llm.py` and `jobs.py` exactly as described in CLAUDE.md's design rules.
> - LLM client for gemini / openrouter / groq (httpx), strict-JSON prompts for TITLE BLOCK and BOM crops,
>   cache, token bucket, backoff, `RateLimited`, `LLMUnavailable`, `enabled()`.
> - Extraction steps: ingest → title_block → bom → callouts → ai_assist → persist. ai_assist only runs for
>   missing/low-confidence fields (and low-confidence BOM rows on scans) and sends only crops; if no provider, it
>   records "skipped" and marks fields needs_review. persist normalises every bbox to 0..1 and clamps it.
> - Mesh documents: just ingest (trimesh properties: bbox size, volume, area, watertight, triangles) → `pipeline/mesh.py`.
> - Atomic job claiming (`UPDATE … WHERE status IN (…)`), recovery of `running` jobs on startup, worker thread,
>   `run_pending_once()` for tests.

**Paste (8b):**
> Phase 8b: full API in `main.py`: upload (stream to disk, sha256, enqueue), list/get documents (with sheets,
> title_block, bom, callouts, job), sheet image, original file, reprocess, delete, `PATCH /api/{title_block|bom|callout}/{id}`
> with audit row, add missing title field, delete BOM row (audited), list corrections, `GET /api/bom` query
> (q, material, part_number, min_qty), and serve `frontend/dist` if it exists.
> Then pytest: conftest uploads every sample into a temp DATA_DIR with START_WORKER=0 and runs jobs synchronously.
> Tests: title-block values vs expected.json, BOM rows/qty/material/parent, callouts present, every row has a valid
> sheet_index and 0..1 bbox, rotated text + GD&T, mesh properties, BOM query, correction creates an audit row, and a
> **rate-limit test**: fake the LLM to raise RateLimited once → the job is in retry_wait with checkpoints
> [ingest, title_block, bom, callouts] → rerun → done, and ingest ran only once.
> Run pytest and fix failures. If a test is wrong rather than the code, explain why before changing it.

**Check it yourself:** `pytest -q` passes. Read the rate-limit test and explain to yourself why it proves fault tolerance.

---

## Phase 9: Diff engine

**Paste:**
> Phase 9: `pipeline/diff.py` + diff job steps (metadata → visual → finalize) + `POST/GET /api/diffs`.
> - Title block key by key. BOM: pair by item_no (if part numbers compatible), then by part_number; compare keys
>   ignoring punctuation so OCR noise ("BRK. 100" vs "BRK-100") is not a change; list changed fields, added, removed.
> - Callouts: same text in a new place = moved; same kind within ~6% of the sheet with different text = modified
>   (critical flag kept); rest added/removed.
> - Vector geometry: primitives + text segments keyed by (shape, quantised position); multiset intersection cancels
>   unchanged; same shape elsewhere = moved; rest added/removed; cluster into regions with union-find; mixed = modified.
> - Raster: ECC translation alignment, Otsu ink masks, compare with 5×5 dilation tolerance, cluster into regions.
> - Mesh: property deltas + surface sampling with a KD-tree → added/removed 3D boxes.
> - Plain-English summary lines.
> Add tests for bracket PDF, floor plan, scans and meshes using expected.json, run all tests, then print the
> bracket summary for me.

**Check it yourself:** the summary lists qty 4→6, STEEL 1045→4140, 2.2 removed, 5 added, 120→125, and H7→H8 as CRITICAL.

---

## Phase 10: Frontend

**Paste:**
> Phase 10: React + Vite frontend (JavaScript). Remember the Rollup wasm override from CLAUDE.md.
> - `api.js` fetch wrapper; hash routing in `main.jsx` (#/ library, #/doc/:id, #/diff/:id, #/bom); header shows AI
>   status and a user name stored in localStorage (used for the audit trail).
> - `DrawingCanvas.jsx`: image + SVG overlay inside one CSS-transformed stage; wheel zoom around the cursor (non-passive
>   listener), drag to pan, fit/zoom buttons, overlays from normalised bboxes, click to select, `focus` prop zooms to a box.
>   Optional underlay image for onion-skin compare.
> - `Library.jsx`: drag-and-drop upload, documents grouped by part, live status (polling), reprocess/delete, tick 2 →
>   Compare.
> - `DocumentView.jsx`: sheet tabs, layer toggles, side panel tabs Title block / BOM (indented hierarchy) / Callouts /
>   Audit; confidence + source badges; click row ↔ highlight box; `EditableCell.jsx` click-to-edit with a reason prompt.
> - `DiffView.jsx`: Rev A / Rev B / overlay modes, colour legend (added green, removed red, moved blue, modified amber),
>   summary, BOM/callout/region tables that zoom to the change.
> - `MeshViewer.jsx`: three.js + OrbitControls, STL/OBJ/PLY loaders, ghost wireframe of Rev A, 3D diff boxes.
> - `BomSearch.jsx`. Clean, professional CSS.
> Then run backend + frontend, and walk me through testing each screen.

**Check it yourself:** do the demo from the README by hand: upload samples, click BOM rows, correct a value and see it
in Audit, compare A/B, open the 3D diff.

---

## Phase 11: Docs, Docker, polish

**Paste:**
> Phase 11: write `ARCHITECTURE.md` (overview diagram; programmatic vs AI table; resolution/tiling/cropping/rotated
> text; normalised coordinate mapping; diff engine; fault tolerance; audit trail; honest limitations on dense
> blueprints; how to scale it; deployment notes: Vercel/Netlify serverless can't run Tesseract + a worker, so use a
> container host like Render/Railway/HF Spaces). Write `README.md` (install on Windows, run, demo walkthrough, tests,
> enabling AI, project map, requirement → file checklist). Add `.env.example`, `.gitignore`, a multi-stage
> `Dockerfile` (node build → python + tesseract) and `docker-compose.yml`. Also add `samples/fetch_floorplancad.py`
> (uses `fiftyone.utils.huggingface.load_from_hub("Voxel51/FloorPlanCAD", max_samples=n)` (PNGs) and makes a modified
> Rev B of each). Finally run all tests once more.

**Check it yourself:** a friend could follow the README alone on a clean machine.

---

## Phase 12: Deploy a free public demo link (Render free tier)

Why Render: Hugging Face Docker Spaces now need a paid plan; Vercel/Netlify can't run Tesseract or a background worker.
Render's free web service runs our Docker image, but it has limits that shape the design:
512 MB RAM, 0.1 CPU, it sleeps after 15 min idle (about 1 min to wake), and **its disk is wiped** on every
sleep, restart and redeploy.

**Before this phase:** push the repo to GitHub (public, or private and connected to Render). Create a free account at
render.com (no card needed for the free web service at the time of writing; check during signup).

**Paste:**
> Phase 12: prepare a free public demo deployment on Render's free web service (512 MB RAM, 0.1 CPU, ephemeral disk,
> sleeps after 15 min idle). No paid services.
> 1. DEMO_MODE env var (default off). When on:
>    - at startup, if the DB has no documents, automatically upload the committed samples (bracket PDFs A/B, the
>      floor plans A/B, one FloorPlanCAD pair, the STLs; the scans only if DEMO_INCLUDE_SCANS=1 because OCR is slow on
>      0.1 CPU), process them in the worker and create the A→B diffs, so a visitor always sees ready results even
>      after the disk is wiped;
>    - show a dismissible banner: "Public demo: data resets when the server sleeps. First load may take ~1 minute.";
>    - documents created by the seeder can't be deleted (403), but visitors may upload their own;
>    - an upload size limit (MAX_UPLOAD_MB, default 15) enforced while streaming, with a clear 413 error;
>    - a simple per-IP rate limit on uploads (e.g. 10/hour, in memory, no new library);
>    - force LLM_PROVIDER=none unless DEMO_ALLOW_LLM=1, so nobody can spend my AI quota.
> 2. Memory safety for 512 MB: check the peak memory of processing each sample (e.g. with `tracemalloc` or psutil if
>    already installed; otherwise skip) and, if needed, lower DISPLAY_DPI / MAX_DISPLAY_PX / OCR_TILE_PX via env vars
>    in the Render config only. Never change the local defaults the tests rely on.
> 3. Make the container listen on Render's `PORT` env var (default 8000).
> 4. Add `render.yaml` (Blueprint): one free web service, Docker runtime, healthCheckPath /api/health, envVars
>    DEMO_MODE=1, LLM_PROVIDER=none and the low-memory settings.
> 5. Tests: demo seeding is idempotent (a restart doesn't duplicate data), seeded docs can't be deleted, an oversized
>    upload gets 413, the LLM is forced off in demo mode. The existing tests must still pass with DEMO_MODE off.
> 6. README "Live demo" section: the link placeholder, what the recruiter should click first, and the honest limits
>    (cold start, slow scans, data resets).
> Then give me step-by-step instructions to deploy it from the Render dashboard (New → Blueprint → my repo), and how
> to read the logs if the build or a health check fails.

**Deploy (you, in the browser):**
1. Render dashboard → **New → Blueprint** → select your GitHub repo → it reads `render.yaml` → **Apply**.
2. Wait for the build (first time ~5–10 min) and open the `https://<name>.onrender.com` link.
3. Wait about 1 minute on the first visit, then check: Library shows the samples as **done**, and the diffs open.
4. Test from your phone too (a different network = what the recruiter sees).

**Check it yourself:**
- The link works after 20+ minutes of no use (wake-up works and the demo data reappears).
- Uploading a 30 MB file is refused politely.
- Deleting a demo document is refused.

**Before you send the link:** open it yourself ~2 minutes earlier so it's awake when the recruiter clicks.
In your message include: the link, the GitHub repo link, "first load can take ~1 minute (free hosting)", and
3 things to try (open bracket_revA.pdf and click a BOM row; open the bracket A→B diff; correct a value and see
the Audit tab).

**If it runs out of memory** (Render logs show the service restarting during processing): ask Claude Code to lower
the Render-only memory settings further, or to leave the scans out of the demo seed (the default above).

---

## If you get stuck
- **Error you don't understand** → paste it: *"Explain this error simply, find the root cause, fix it, and rerun."*
- **Claude goes off track** → press `Esc` to stop it, then *"Undo that. Let's go back to the plan: …"* (or `git checkout .`).
- **Tests failing repeatedly** → *"Stop changing code. List the failing tests, what each expects, and what we get.
  Then propose one fix at a time."*
- **Before submitting** → *"Act as a strict reviewer for this take-home. Check every requirement in CLAUDE.md, list what's
  missing or weak, and rank by impact."*
- **Prepare for the interview** → *"Quiz me with 10 questions an interviewer would ask about this architecture, one at
  a time."*
