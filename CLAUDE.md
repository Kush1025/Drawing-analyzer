# CLAUDE.md – Engineering Drawing Analyzer (take-home assignment)

Claude Code reads this file at the start of every session. Keep it in the project root.

## What we are building
A full-stack app that ingests engineering drawings (vector PDF incl. multi-sheet, SVG, raster scans PNG/JPG/TIFF)
and 3D meshes (STL/OBJ), extracts manufacturing metadata, and compares two revisions.

1. **Ingestion**: multi-format upload; large high-res drawings must keep small-font detail (tolerances, notes).
2. **Extraction**
   - Title block: part_number, revision, material, scale, units, author, date (+ title, sheet)
   - BOM: item_no, part_number, name, qty, material, parent/child (item "2.1" is child of "2") → DB rows, queryable
   - Callouts: dimensions, ± and +x/-y tolerances, ISO fits (H7), GD&T frames, threads, surface finish, notes; flag critical
3. **Revision diff (Rev A → Rev B)**: title-block changes, BOM changes (qty 4→6, material changed, added/removed rows),
   callout changes, and visual/geometric regions (added / removed / moved / modified).
4. **Frontend**: pan-and-zoom canvas (3D viewport for meshes) with interactive overlay boxes for BOM rows, callouts and
   diff regions; engineers can correct any field; every correction is stored in an audit trail.

## Non-negotiable design rules
- **Hybrid processing**: extract programmatically first (vector text/paths via PyMuPDF, OCR via Tesseract, regex,
  geometry). Use a vision LLM ONLY for missing/low-confidence fields, and send ONLY a high-DPI crop of that region,
  never a whole sheet. The app must work fully with no API key.
- **Async + checkpointed jobs**: upload returns immediately. Jobs are DB rows; each step writes its output to
  `data/work/job_<id>/<step>.json` (write tmp file, then rename) and appends the step name to `job.checkpoints`.
  On retry/restart, finished steps are skipped.
- **Rate limits**: LLM client = disk cache → token bucket (LLM_RPM) → retry with exponential backoff + jitter, honouring
  Retry-After → if still throttled raise `RateLimited(retry_after)`; the runner sets the job to `retry_wait` with
  `next_run_at` (NOT a failure). 401/403/404 → degrade gracefully and mark fields "needs review".
- **Traceability**: every extracted row stores `sheet_index`, `bbox=[x0,y0,x1,y1]` **normalised 0..1, top-left origin**,
  `confidence` (0..1) and `source` (`vector|ocr|llm|manual`).
- **Audit trail**: corrections are append-only rows (who, when, entity, field, old, new, previous source, reason).
  A corrected value gets `source=manual`, `confidence=1.0`.

## Stack (do not swap without asking me)
- Backend: Python 3.11+, FastAPI, SQLAlchemy 2 + SQLite (WAL mode), PyMuPDF (`import pymupdf`), OpenCV
  (`opencv-python-headless`), pytesseract, numpy, httpx, trimesh, scipy, reportlab (sample generation), pytest
- Frontend: React 18 + Vite 5 (plain JavaScript, no TypeScript), three.js. No UI framework, one `styles.css`.
- Background worker: a thread started in the FastAPI lifespan; also runnable as `python -m app.jobs`.

## Folder layout
```
backend/app/{config.py, db.py, models.py, jobs.py, main.py}
backend/app/pipeline/{textutils.py, ingest.py, ocr.py, titleblock.py, bom.py, callouts.py, llm.py, diff.py, mesh.py}
backend/tests/{conftest.py, test_extraction.py, test_diff_and_jobs.py}
frontend/src/{main.jsx, api.js, styles.css, components/*.jsx}
samples/{generate_samples.py, expected.json, *_revA.*, *_revB.*}
README.md  ARCHITECTURE.md  Dockerfile  docker-compose.yml  .env.example
```

## Commands
- Backend: `cd backend && uvicorn app.main:app --reload --port 8000`
- Tests: `cd backend && pytest -q`
- Frontend: `cd frontend && npm run dev` (Vite proxies `/api` → `http://localhost:8000`)
- Samples: `python samples/generate_samples.py`

## Environment notes (my machine: Windows)
- Use Windows-friendly commands and paths. Python venv: `backend\.venv\Scripts\activate`.
- Tesseract must be on PATH (`tesseract --version`). If not, set `pytesseract.pytesseract.tesseract_cmd` from an
  env var `TESSERACT_CMD`.
- Vite/Rollup native binary fails on this machine → `frontend/package.json` must contain
  `"overrides": { "rollup": "npm:@rollup/wasm-node@^4.24.0" }`. After changing it, delete `node_modules` and
  `package-lock.json` and reinstall.

## How I want you to work
- I am learning. After each phase, explain what you built in simple language (what, why, how to check it).
- Before writing code for a phase, show a short plan and wait for my OK.
- Run the tests / the code you wrote before saying a phase is done. Never claim something works without running it.
- Small, readable modules with a docstring at the top explaining the approach in plain English.
- Don't add features or libraries I didn't ask for. Ask if something is ambiguous.
- Suggest a git commit message at the end of each phase.
