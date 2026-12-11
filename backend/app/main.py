"""FastAPI application: the REST API the frontend uses.

Startup ("lifespan"): create folders and tables, put back jobs left "running" by a crash, and start the background
worker thread (unless START_WORKER=0, which tests use to run jobs synchronously). Shutdown stops the worker.

Endpoints, briefly:
- Documents: upload (streamed to disk, SHA-256, a job is queued, 202 returned at once), list, get everything about
  one document, its sheet images and original file, reprocess, delete.
- Corrections: PATCH a title-block field, BOM row or callout; add a missing title field; delete a BOM row. Every
  change writes append-only audit rows (who, when, what, old -> new, previous source, why) and the corrected row
  becomes source=manual, confidence=1.0. Audit rows also keep the row's natural key so a reprocess can re-apply them.
- Queries: audit trail, and BOM search across all documents (q, material, part_number, min_qty).
- Diffs: POST two processed documents (Rev A, Rev B) to queue a comparison job; GET the result (changes, regions,
  plain-English summary). Deleting a document also deletes the diffs that use it.
- Anything else: the built frontend (frontend/dist) if it exists. Unknown /api/... paths always get a JSON 404.

Public demo (DEMO_MODE=1, see app/demo.py): the sample documents are seeded (normally already at image build time)
and can't be deleted (403); uploads are limited in size (413, MAX_UPLOAD_MB) and per client IP (429,
UPLOAD_RATE_PER_HOUR); /api/health reports demo=true so the frontend shows its banner.

Run:  cd backend && uvicorn app.main:app --reload --port 8000     (interactive docs: /docs)
"""
import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app import config, jobs
from app.db import get_db, init_db
from app.models import BomItem, Callout, Correction, Diff, Document, Job, Sheet, TitleBlockField
from app.pipeline import llm
from app.pipeline.titleblock import LABELS

FRONTEND_DIST = config.ROOT_DIR / "frontend" / "dist"
CHUNK = 1024 * 1024
KINDS = {".pdf": "pdf", ".svg": "svg", ".png": "image", ".jpg": "image", ".jpeg": "image", ".tif": "image",
         ".tiff": "image", ".stl": "mesh", ".obj": "mesh", ".ply": "mesh"}
EDITABLE = {
    "title_block": (TitleBlockField, {"value"}),
    "bom": (BomItem, {"item_no", "part_number", "name", "qty", "material"}),
    "callout": (Callout, {"kind", "text", "nominal", "tol_plus", "tol_minus", "critical"}),
}
BUSY = ("queued", "running", "retry_wait")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    jobs.recover_stale()
    if config.START_WORKER:
        jobs.start_worker()
    if config.DEMO_MODE:
        from app import demo
        demo.start_seeding()          # a no-op on an image whose samples were processed at build time
    yield
    jobs.stop_worker()


app = FastAPI(title="Engineering Drawing Analyzer", lifespan=lifespan)


# ------------------------------------------------------------------------------------------------------------
# Serializers (ORM row -> plain dict for JSON)
# ------------------------------------------------------------------------------------------------------------
def _iso(dt):
    return dt.isoformat() if dt else None


def _trace(r) -> dict:
    return {"id": r.id, "sheet_index": r.sheet_index, "bbox": r.bbox, "confidence": r.confidence, "source": r.source}


def ser_title(f: TitleBlockField) -> dict:
    return {**_trace(f), "field": f.field, "value": f.value, "needs_review": f.needs_review}


def ser_bom(b: BomItem) -> dict:
    return {**_trace(b), "item_no": b.item_no, "part_number": b.part_number, "name": b.name, "qty": b.qty,
            "material": b.material, "parent_item_no": b.parent_item_no, "level": b.level,
            "needs_review": b.needs_review}


def ser_callout(c: Callout) -> dict:
    return {**_trace(c), "kind": c.kind, "text": c.text, "nominal": c.nominal, "tol_plus": c.tol_plus,
            "tol_minus": c.tol_minus, "critical": c.critical}


def ser_sheet(s: Sheet) -> dict:
    return {"index": s.index, "width": s.width, "height": s.height, "image_w": s.image_w, "image_h": s.image_h,
            "text_source": s.text_source, "image_url": f"/api/documents/{s.document_id}/sheets/{s.index}/image"}


def ser_job(j: Job | None) -> dict | None:
    if j is None:
        return None
    return {"id": j.id, "kind": j.kind, "status": j.status, "current_step": j.current_step,
            "checkpoints": j.checkpoints, "attempts": j.attempts, "next_run_at": _iso(j.next_run_at),
            "error": j.error, "log": j.log, "created_at": _iso(j.created_at), "updated_at": _iso(j.updated_at)}


def ser_correction(c: Correction) -> dict:
    return {"id": c.id, "user": c.user, "created_at": _iso(c.created_at), "document_id": c.document_id,
            "entity_type": c.entity_type, "entity_id": c.entity_id, "entity_key": c.entity_key, "field": c.field,
            "old_value": c.old_value, "new_value": c.new_value, "previous_source": c.previous_source,
            "reason": c.reason}


def latest_job(db: Session, doc_id: int) -> Job | None:
    return db.scalars(select(Job).where(Job.document_id == doc_id).order_by(Job.id.desc())).first()


def ser_doc(d: Document, job: Job | None) -> dict:
    return {"id": d.id, "filename": d.filename, "kind": d.kind, "part_group": d.part_group,
            "revision_label": d.revision_label, "sha256": d.sha256, "status": d.status, "page_count": d.page_count,
            "meta": d.meta, "created_at": _iso(d.created_at), "job": ser_job(job), "seeded": is_seeded(d)}


def is_seeded(d: Document) -> bool:
    """Created by the demo seeder (app/demo.py), not uploaded by a visitor."""
    return bool((d.meta or {}).get("seeded"))


def get_doc_or_404(db: Session, doc_id: int) -> Document:
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404, f"document {doc_id} not found")
    return doc


# ------------------------------------------------------------------------------------------------------------
# Health
# ------------------------------------------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"ok": True, "demo": config.DEMO_MODE,
            "ai": {"enabled": llm.enabled(), "provider": config.LLM_PROVIDER, "model": config.LLM_MODEL or None,
                   "cache_only": config.LLM_CACHE_ONLY}}


# ------------------------------------------------------------------------------------------------------------
# Documents
# ------------------------------------------------------------------------------------------------------------
def guess_group_and_rev(filename: str):
    """'bracket_revA.pdf' -> ('bracket', 'A'); 'part.pdf' -> ('part', None)."""
    stem = Path(filename).stem
    m = re.match(r"(.+?)[_\- ]?rev[_\- ]?([A-Za-z0-9]{1,3})(?:[_\- ].*)?$", stem, re.IGNORECASE)
    return (m.group(1), m.group(2).upper()) if m else (stem, None)


def upload_limit_bytes() -> int | None:
    """Max upload size: only enforced in the public demo."""
    return config.MAX_UPLOAD_MB * 1024 * 1024 if config.DEMO_MODE else None


def create_document(db: Session, stream, filename: str, part_group=None, revision_label=None,
                    meta=None, max_bytes=None) -> tuple[Document, Job]:
    """Store an uploaded file and queue its extraction job. Used by the upload endpoint and the demo seeder."""
    name = Path(filename or "upload").name
    kind = KINDS.get(Path(name).suffix.lower())
    if kind is None:
        raise HTTPException(400, f"unsupported file type '{Path(name).suffix}'. "
                                 f"Supported: {', '.join(sorted(KINDS))}")
    config.ensure_dirs()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[-100:]
    dest = config.UPLOAD_DIR / f"{uuid.uuid4().hex[:12]}_{safe}"
    sha = hashlib.sha256()
    size = 0
    with open(dest, "wb") as out:                      # stream: never the whole file in memory
        while chunk := stream.read(CHUNK):
            size += len(chunk)
            if max_bytes is not None and size > max_bytes:
                break
            sha.update(chunk)
            out.write(chunk)
    if max_bytes is not None and size > max_bytes:
        dest.unlink(missing_ok=True)
        raise HTTPException(413, f"file is larger than {max_bytes // (1024 * 1024)} MB (the demo's upload limit)")
    if size == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "empty file")

    group, rev = guess_group_and_rev(name)
    doc = Document(filename=name, stored_path=str(dest), kind=kind, part_group=part_group or group,
                   revision_label=revision_label or rev, sha256=sha.hexdigest(), status="queued",
                   meta={"size_bytes": size, **(meta or {})})
    db.add(doc)
    db.commit()
    return doc, jobs.enqueue(db, "extract", document_id=doc.id)


class UploadRateLimiter:
    """In-memory sliding window: at most `limit` uploads per client IP per hour (public demo only)."""

    def __init__(self):
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()

    def check(self, ip: str, limit: int, window: float = 3600.0) -> None:
        now = time.monotonic()
        with self.lock:
            q = self.hits[ip]
            while q and now - q[0] >= window:
                q.popleft()
            if len(q) >= limit:
                wait = int(window - (now - q[0])) + 1
                raise HTTPException(429, f"upload limit reached ({limit} per hour); try again in {wait // 60 + 1} min",
                                    headers={"Retry-After": str(wait)})
            q.append(now)


upload_limiter = UploadRateLimiter()


def client_ip(request: Request) -> str:
    """The visitor's IP: the first X-Forwarded-For entry (set by Render's proxy), else the socket address.
    A client can forge that header, so this limit is a speed bump for a demo, not a security boundary."""
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown")


@app.post("/api/documents", status_code=202)
def upload(request: Request, file: UploadFile = File(...), part_group: str | None = Form(None),
           revision_label: str | None = Form(None), db: Session = Depends(get_db)):
    max_bytes = upload_limit_bytes()
    if max_bytes is not None:
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes + 64 * 1024:   # + room for the multipart envelope
            raise HTTPException(413, f"file is larger than {config.MAX_UPLOAD_MB} MB (the demo's upload limit)")
        upload_limiter.check(client_ip(request), config.UPLOAD_RATE_PER_HOUR)
    doc, job = create_document(db, file.file, file.filename, part_group, revision_label, max_bytes=max_bytes)
    return ser_doc(doc, job)


@app.get("/api/documents")
def list_documents(db: Session = Depends(get_db)):
    docs = db.scalars(select(Document).order_by(Document.id.desc())).all()
    return [ser_doc(d, latest_job(db, d.id)) for d in docs]


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: int, db: Session = Depends(get_db)):
    d = get_doc_or_404(db, doc_id)
    return {**ser_doc(d, latest_job(db, d.id)),
            "sheets": [ser_sheet(s) for s in d.sheets],
            "title_block": [ser_title(f) for f in sorted(d.title_block, key=lambda f: list(LABELS).index(f.field)
                                                         if f.field in LABELS else 99)],
            "bom": [ser_bom(b) for b in sorted(d.bom_items, key=lambda b: b.id)],
            "callouts": [ser_callout(c) for c in sorted(d.callouts, key=lambda c: (c.sheet_index, c.id))]}


@app.get("/api/documents/{doc_id}/sheets/{index}/image")
def sheet_image(doc_id: int, index: int, db: Session = Depends(get_db)):
    sheet = db.scalar(select(Sheet).where(Sheet.document_id == doc_id, Sheet.index == index))
    if sheet is None or not sheet.image_path or not Path(sheet.image_path).exists():
        raise HTTPException(404, "sheet image not found")
    return FileResponse(sheet.image_path, media_type="image/png")


@app.get("/api/documents/{doc_id}/file")
def original_file(doc_id: int, db: Session = Depends(get_db)):
    d = get_doc_or_404(db, doc_id)
    if not Path(d.stored_path).exists():
        raise HTTPException(404, "original file is missing")
    return FileResponse(d.stored_path, filename=d.filename)


@app.post("/api/documents/{doc_id}/reprocess", status_code=202)
def reprocess(doc_id: int, db: Session = Depends(get_db)):
    d = get_doc_or_404(db, doc_id)
    job = latest_job(db, doc_id)
    if job and job.status in BUSY:
        raise HTTPException(409, f"document is already being processed (job {job.id} is {job.status})")
    d.status = "queued"
    db.commit()
    return ser_doc(d, jobs.enqueue(db, "extract", document_id=doc_id))


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int, db: Session = Depends(get_db)):
    d = get_doc_or_404(db, doc_id)
    if config.DEMO_MODE and is_seeded(d):
        raise HTTPException(403, "this is one of the demo's sample documents and can't be deleted; "
                                 "upload your own file to try deleting")
    diff_ids = db.scalars(select(Diff.id).where(or_(Diff.doc_a_id == doc_id, Diff.doc_b_id == doc_id))).all()
    jobs_q = select(Job).where(or_(Job.document_id == doc_id, Job.diff_id.in_(diff_ids)))
    all_jobs = db.scalars(jobs_q).all()
    if any(j.status == "running" for j in all_jobs):
        raise HTTPException(409, "document (or a diff using it) is being processed right now; try again in a moment")
    job_ids = [j.id for j in all_jobs]
    stored = Path(d.stored_path)
    # Diffs that use this document are meaningless without it: delete them and their jobs explicitly.
    db.execute(delete(Job).where(Job.id.in_(job_ids)))
    db.execute(delete(Diff).where(Diff.id.in_(diff_ids)))
    db.delete(d)                      # sheets and extracted rows go with it; corrections have no FK and stay
    db.commit()
    stored.unlink(missing_ok=True)
    shutil.rmtree(config.RENDER_DIR / str(doc_id), ignore_errors=True)
    for jid in job_ids:
        shutil.rmtree(config.WORK_DIR / f"job_{jid}", ignore_errors=True)
    return {"deleted": doc_id, "diffs_deleted": list(diff_ids)}


# ------------------------------------------------------------------------------------------------------------
# Revision diffs
# ------------------------------------------------------------------------------------------------------------
class DiffBody(BaseModel):
    doc_a_id: int
    doc_b_id: int


def latest_diff_job(db: Session, diff_id: int) -> Job | None:
    return db.scalars(select(Job).where(Job.diff_id == diff_id).order_by(Job.id.desc())).first()


def ser_diff(df: Diff, job: Job | None, full: bool) -> dict:
    out = {"id": df.id, "doc_a_id": df.doc_a_id, "doc_b_id": df.doc_b_id, "status": df.status,
           "created_at": _iso(df.created_at), "job": ser_job(job),
           "summary": (df.result or {}).get("summary")}
    if full:
        out["result"] = df.result
    return out


@app.post("/api/diffs", status_code=202)
def create_diff(body: DiffBody, db: Session = Depends(get_db)):
    if body.doc_a_id == body.doc_b_id:
        raise HTTPException(422, "pick two different documents")
    a, b = get_doc_or_404(db, body.doc_a_id), get_doc_or_404(db, body.doc_b_id)
    for d in (a, b):
        if d.status != "done":
            raise HTTPException(409, f"document {d.id} ({d.filename}) is not processed yet (status {d.status})")
    if (a.kind == "mesh") != (b.kind == "mesh"):
        raise HTTPException(422, "a 3D mesh can only be compared with another mesh, a drawing with a drawing")
    df, job = start_diff(db, a, b)
    return ser_diff(df, job, full=False)


def start_diff(db: Session, a: Document, b: Document) -> tuple[Diff, Job]:
    """Create a Rev A -> Rev B diff and queue its job. Used by POST /api/diffs and the demo seeder."""
    df = Diff(doc_a_id=a.id, doc_b_id=b.id, status="queued")
    db.add(df)
    db.commit()
    return df, jobs.enqueue(db, "diff", diff_id=df.id)


@app.get("/api/diffs")
def list_diffs(db: Session = Depends(get_db)):
    return [ser_diff(df, latest_diff_job(db, df.id), full=False)
            for df in db.scalars(select(Diff).order_by(Diff.id.desc())).all()]


@app.get("/api/diffs/{diff_id}")
def get_diff(diff_id: int, db: Session = Depends(get_db)):
    df = db.get(Diff, diff_id)
    if df is None:
        raise HTTPException(404, f"diff {diff_id} not found")
    return ser_diff(df, latest_diff_job(db, diff_id), full=True)


# ------------------------------------------------------------------------------------------------------------
# Corrections (append-only audit trail)
# ------------------------------------------------------------------------------------------------------------
class PatchBody(BaseModel):
    changes: dict[str, Any]
    user: str = "anonymous"
    reason: str | None = None


class AddFieldBody(BaseModel):
    field: str
    value: str
    user: str = "anonymous"
    reason: str | None = None


def entity_key(entity: str, row) -> str:
    """The row's natural key (stable across reprocessing), stored on each audit row."""
    if entity == "title_block":
        return row.field
    if entity == "bom":
        return row.item_no
    return f"{row.sheet_index}:{row.text}"


def _text(v):
    return None if v is None else str(v)


@app.patch("/api/{entity}/{row_id}")
def correct(entity: str, row_id: int, body: PatchBody, db: Session = Depends(get_db)):
    if entity not in EDITABLE:
        raise HTTPException(404, "Not Found")
    model, allowed = EDITABLE[entity]
    row = db.get(model, row_id)
    if row is None:
        raise HTTPException(404, f"{entity} row {row_id} not found")
    bad = sorted(set(body.changes) - allowed)
    if bad:
        raise HTTPException(422, f"field(s) {bad} cannot be edited on {entity}; allowed: {sorted(allowed)}")
    if not body.changes:
        raise HTTPException(422, "no changes given")

    previous_source = row.source
    written = []
    for field, value in body.changes.items():
        try:
            new = jobs.coerce_value(model, field, _text(value))
        except (TypeError, ValueError):
            raise HTTPException(422, f"invalid value for {field}: {value!r}")
        old = getattr(row, field)
        if new == old:
            continue
        audit = Correction(user=body.user, document_id=row.document_id, entity_type=entity, entity_id=row.id,
                           entity_key=entity_key(entity, row), field=field, old_value=_text(old),
                           new_value=_text(new), previous_source=previous_source, reason=body.reason)
        db.add(audit)
        setattr(row, field, new)
        if entity == "bom" and field == "item_no":
            row.parent_item_no = new.rsplit(".", 1)[0] if new and "." in new else None
            row.level = new.count(".") if new else 0
        written.append(audit)
    if written:
        row.source, row.confidence = "manual", 1.0
        if hasattr(row, "needs_review"):
            row.needs_review = False
    db.commit()
    ser = {"title_block": ser_title, "bom": ser_bom, "callout": ser_callout}[entity]
    return {"row": ser(row), "corrections": [ser_correction(c) for c in written]}


@app.post("/api/documents/{doc_id}/title_block", status_code=201)
def add_title_field(doc_id: int, body: AddFieldBody, db: Session = Depends(get_db)):
    get_doc_or_404(db, doc_id)
    if body.field not in LABELS:
        raise HTTPException(422, f"unknown title-block field '{body.field}'; known: {list(LABELS)}")
    row = db.scalar(select(TitleBlockField).where(TitleBlockField.document_id == doc_id,
                                                  TitleBlockField.field == body.field))
    if row is not None and row.value not in (None, ""):
        raise HTTPException(409, f"'{body.field}' already has a value; use PATCH /api/title_block/{row.id}")
    previous_source = row.source if row else None
    if row is None:
        row = TitleBlockField(document_id=doc_id, field=body.field, sheet_index=0, bbox=None)
        db.add(row)
        db.flush()
    row.value, row.source, row.confidence, row.needs_review = body.value, "manual", 1.0, False
    audit = Correction(user=body.user, document_id=doc_id, entity_type="title_block", entity_id=row.id,
                       entity_key=body.field, field="value", old_value=None, new_value=body.value,
                       previous_source=previous_source, reason=body.reason)
    db.add(audit)
    db.commit()
    return {"row": ser_title(row), "corrections": [ser_correction(audit)]}


@app.delete("/api/bom/{row_id}")
def delete_bom_row(row_id: int, user: str = "anonymous", reason: str | None = None, db: Session = Depends(get_db)):
    row = db.get(BomItem, row_id)
    if row is None:
        raise HTTPException(404, f"bom row {row_id} not found")
    audit = Correction(user=user, document_id=row.document_id, entity_type="bom", entity_id=row.id,
                       entity_key=row.item_no, field=jobs.DELETED, old_value=json.dumps(ser_bom(row)),
                       new_value=None, previous_source=row.source, reason=reason)
    db.add(audit)
    db.delete(row)
    db.commit()
    return {"deleted": row_id, "corrections": [ser_correction(audit)]}


@app.get("/api/corrections")
def list_corrections(document_id: int | None = None, db: Session = Depends(get_db)):
    q = select(Correction).order_by(Correction.created_at.desc(), Correction.id.desc())
    if document_id is not None:
        q = q.where(Correction.document_id == document_id)
    return [ser_correction(c) for c in db.scalars(q).all()]


# ------------------------------------------------------------------------------------------------------------
# BOM query across documents
# ------------------------------------------------------------------------------------------------------------
@app.get("/api/bom")
def query_bom(q: str | None = None, material: str | None = None, part_number: str | None = None,
              min_qty: float | None = None, document_id: int | None = None, db: Session = Depends(get_db)):
    stmt = select(BomItem, Document).join(Document, BomItem.document_id == Document.id)
    if q:
        like = f"%{q}%"
        stmt = stmt.where(or_(BomItem.name.ilike(like), BomItem.part_number.ilike(like),
                              BomItem.material.ilike(like), BomItem.item_no.ilike(like)))
    if material:
        stmt = stmt.where(BomItem.material.ilike(f"%{material}%"))
    if part_number:
        stmt = stmt.where(BomItem.part_number.ilike(f"%{part_number}%"))
    if min_qty is not None:
        stmt = stmt.where(BomItem.qty >= min_qty)
    if document_id is not None:
        stmt = stmt.where(BomItem.document_id == document_id)
    rows = db.execute(stmt.order_by(Document.id, BomItem.id).limit(500)).all()
    return [{**ser_bom(b), "document_id": d.id, "filename": d.filename, "part_group": d.part_group,
             "revision_label": d.revision_label} for b, d in rows]


# ------------------------------------------------------------------------------------------------------------
# Frontend (registered last, so every /api route above wins)
# ------------------------------------------------------------------------------------------------------------
@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str):
    if path == "api" or path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)   # never index.html for API paths
    dist = Path(FRONTEND_DIST)
    if dist.is_dir():
        target = (dist / path).resolve()
        if path and target.is_file() and dist.resolve() in target.parents:
            return FileResponse(target)
        if (dist / "index.html").exists():
            return FileResponse(dist / "index.html")
    return JSONResponse({"detail": "Not Found"}, status_code=404)
