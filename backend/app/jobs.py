"""Background jobs: async, checkpointed, rate-limit aware.

A job is a row in the ``jobs`` table. Uploading only creates the row (status ``queued``); a worker thread picks it up.

Steps and checkpoints
---------------------
A drawing goes through  ingest -> title_block -> bom -> callouts -> ai_assist -> persist,  a mesh through
mesh -> persist, and a revision diff (two processed documents) through  metadata -> visual -> finalize
(the comparisons are in pipeline/diff.py; finalize stores the result on the Diff row). After each step:
  1. its output is written to ``data/work/job_<id>/<step>.json`` (temp file, then rename: never half-written),
  2. the step's name is appended to ``job.checkpoints`` and committed.
Every step reads its inputs from those files, not from memory. So after a crash or a retry the runner simply skips
the steps already in ``checkpoints`` and carries on. (A checkpoint whose file has gone missing is re-run.)

Failures
--------
- ``RateLimited`` (the LLM provider or our own request budget says "later") is NOT a failure: the job goes to
  ``retry_wait`` with ``next_run_at = now + retry_after``. ``attempts`` is not touched, so waiting for a rate limit
  can never use up the job's retries.
- Any other error: ``attempts += 1`` and ``retry_wait`` with a growing delay (10 s, 20 s, 40 s ... max 5 min), until
  JOB_MAX_ATTEMPTS is reached; then ``failed``.

Claiming is atomic: ``UPDATE jobs SET status='running' WHERE id=? AND status IN ('queued','retry_wait')``. If two
workers race for the same job, only one sees rowcount == 1. On startup, jobs still marked ``running`` (the process
died mid-job) are put back to ``queued``; their checkpoints make them resume where they stopped.

Corrections survive reprocessing: ``persist`` replaces the document's extracted rows, then replays the document's
manual corrections (matched by ``entity_key``, e.g. the BOM item number) onto the new rows, including deleted BOM
rows and title fields that were added by hand.

Run a worker on its own:  python -m app.jobs
"""
import logging
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update

from app import config
from app.db import SessionLocal
from app.models import BomItem, Callout, Correction, Diff, Document, Job, Sheet, TitleBlockField
from app.pipeline import diff as differ
from app.pipeline import llm
from app.pipeline.bom import extract_bom, find_header_boxes
from app.pipeline.callouts import default_excludes, extract_callouts
from app.pipeline.ingest import crop_png, ingest, load_sheet, vector_items, write_json_atomic
from app.pipeline.mesh import analyze_mesh
from app.pipeline.textutils import normalize_bbox, union_bbox
from app.pipeline.titleblock import LABELS, REQUIRED, extract_title_block, is_valid, needs_ai

log = logging.getLogger("app.jobs")

STEPS = {
    "extract": ["ingest", "title_block", "bom", "callouts", "ai_assist", "persist"],
    "mesh": ["mesh", "persist"],
    "diff": ["metadata", "visual", "finalize"],
}
LLM_CONFIDENCE = 0.8
REVIEW_BELOW = 0.7
ERROR_BACKOFF_BASE = 10        # seconds; doubles per failed attempt
ERROR_BACKOFF_MAX = 300
LOG_KEEP = 200


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------------------------------------
# Step context: where a job's files live
# ------------------------------------------------------------------------------------------------------------
class Ctx:
    def __init__(self, job_id: int, doc: Document | None = None, diff: Diff | None = None):
        self.job_id = job_id
        self.doc_id = doc.id if doc else None
        self.path = doc.stored_path if doc else None
        self.kind = doc.kind if doc else "diff"
        self.diff_id = diff.id if diff else None
        self.dir = config.WORK_DIR / f"job_{job_id}"
        self.messages = []          # extra lines a step wants in the job log

    def load(self, step: str) -> dict:
        import json
        return json.loads((self.dir / f"{step}.json").read_text(encoding="utf-8"))

    def save(self, step: str, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.dir / f"{step}.json", data)

    def sheets(self) -> list[dict]:
        return [load_sheet(self.doc_id, s["index"]) for s in self.load("ingest")["sheets"]]


# ------------------------------------------------------------------------------------------------------------
# Steps (each returns a JSON-able dict that becomes <step>.json)
# ------------------------------------------------------------------------------------------------------------
def step_ingest(ctx, db):
    return ingest(ctx.path, ctx.doc_id)


def step_title_block(ctx, db):
    sheets = ctx.sheets()
    return {"fields": extract_title_block(sheets, exclude_boxes=find_header_boxes(sheets))}


def step_bom(ctx, db):
    return extract_bom(ctx.sheets(), source_path=ctx.path)


def step_callouts(ctx, db):
    sheets = ctx.sheets()
    return {"callouts": extract_callouts(sheets, default_excludes(sheets, ctx.load("bom")))}


def _title_region(fields, sheet):
    """The title-block area of a sheet (around the fields found), else the bottom-right quarter of the sheet."""
    boxes = [b for f in fields.values() if f["sheet_index"] == sheet["index"]
             for b in (f["bbox"], f["label_bbox"]) if b]
    w, h = sheet["width"], sheet["height"]
    if not boxes:
        return [w / 2, h / 2, w, h]
    x0, y0, x1, y1 = union_bbox(boxes)
    pad = 0.02 * max(w, h)
    return [max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)]


def step_ai_assist(ctx, db):
    """Ask the LLM only about what the programmatic pipeline couldn't read well, sending only crops."""
    fields = ctx.load("title_block")["fields"]
    bom_rows = ctx.load("bom")["rows"]
    sheets = {s["index"]: s for s in ctx.load("ingest")["sheets"]}
    missing = needs_ai(fields)
    weak_rows = [i for i, r in enumerate(bom_rows) if r["source"] == "ocr" and r["confidence"] < REVIEW_BELOW]
    out = {"status": "not_needed", "asked": {"fields": missing, "bom_rows": weak_rows},
           "title_block": {}, "bom": {}, "needs_review_fields": [], "needs_review_rows": [], "notes": []}
    if not missing and not weak_rows:
        return out
    if not llm.enabled():
        out.update(status="skipped", needs_review_fields=missing, needs_review_rows=weak_rows,
                   notes=["no LLM configured: fields left for human review"])
        return out

    try:
        client = llm.get_client()
        if missing:
            sheet_index = next((f["sheet_index"] for f in fields.values()), 0)
            sheet = load_sheet(ctx.doc_id, sheet_index)
            region = _title_region(fields, sheet)
            png = crop_png(ctx.path, sheet_index, normalize_bbox(region, sheet["width"], sheet["height"]),
                           dpi=config.CROP_DPI)
            for field, value in client.read_title_block(png, missing).items():
                if value:
                    valid = is_valid(field, value)
                    out["title_block"][field] = {"value": value, "sheet_index": sheet_index, "bbox": region,
                                                 "label_bbox": None, "valid": valid, "source": "llm",
                                                 "confidence": LLM_CONFIDENCE if valid else 0.5}
        for i in weak_rows:
            row = bom_rows[i]
            sheet = sheets[row["sheet_index"]]
            png = crop_png(ctx.path, row["sheet_index"], normalize_bbox(row["bbox"], sheet["width"], sheet["height"]),
                           dpi=config.CROP_DPI)
            got = client.read_bom_rows(png)
            if len(got) == 1:
                out["bom"][str(i)] = got[0]
        out["status"] = "done"
    except llm.LLMUnavailable as e:
        out["status"] = "unavailable"
        out["notes"].append(f"LLM unavailable: {e}")
        ctx.messages.append(f"ai_assist: LLM unavailable ({e}); fields marked for review")
    still = [f for f in missing if f not in out["title_block"] or out["title_block"][f]["confidence"] < REVIEW_BELOW]
    out["needs_review_fields"] = still
    out["needs_review_rows"] = [i for i in weak_rows if str(i) not in out["bom"]]
    return out


def step_mesh(ctx, db):
    return analyze_mesh(ctx.path)


def _nb(bbox, sheet_dims, sheet_index):
    """Native bbox -> normalised 0..1 (clamped), using that sheet's size."""
    if not bbox:
        return None
    w, h = sheet_dims[sheet_index]
    return normalize_bbox(bbox, w, h)


def step_persist(ctx, db):
    doc = db.get(Document, ctx.doc_id)
    if ctx.kind == "mesh":
        doc.meta = {**(doc.meta or {}), "mesh": ctx.load("mesh")}
        doc.page_count = 0
        doc.status = "done"
        db.commit()
        return {"mesh": True}

    ing, tb, bom, co, ai = (ctx.load(s) for s in ("ingest", "title_block", "bom", "callouts", "ai_assist"))
    for model in (Sheet, TitleBlockField, BomItem, Callout):
        db.execute(delete(model).where(model.document_id == doc.id))

    dims = {s["index"]: (s["width"], s["height"]) for s in ing["sheets"]}
    sources = {s["index"]: s["text_source"] for s in ing["sheets"]}
    for s in ing["sheets"]:
        db.add(Sheet(document_id=doc.id, index=s["index"], width=s["width"], height=s["height"],
                     image_path=s["image_path"], image_w=s["image_w"], image_h=s["image_h"],
                     text_source=s["text_source"]))

    fields = {**tb["fields"], **ai["title_block"]}
    for name in LABELS:
        f = fields.get(name)
        if f:
            db.add(TitleBlockField(
                document_id=doc.id, field=name, value=f["value"], sheet_index=f["sheet_index"],
                bbox=_nb(f["bbox"], dims, f["sheet_index"]), confidence=f["confidence"], source=f["source"],
                needs_review=f["confidence"] < REVIEW_BELOW or name in ai["needs_review_fields"]))
        elif name in REQUIRED:
            db.add(TitleBlockField(document_id=doc.id, field=name, value=None, sheet_index=0, bbox=None,
                                   confidence=0.0, source=sources.get(0, "vector"), needs_review=True))

    for i, r in enumerate(bom["rows"]):
        fix = ai["bom"].get(str(i))
        row = dict(r)
        if fix:
            for k in ("item_no", "part_number", "name", "qty", "material"):
                if fix.get(k) not in (None, ""):
                    row[k] = fix[k]
            row.update(source="llm", confidence=LLM_CONFIDENCE)
            item = str(row["item_no"] or "")
            row["parent_item_no"] = item.rsplit(".", 1)[0] if "." in item else None
            row["level"] = item.count(".")
        qty = row["qty"]
        db.add(BomItem(
            document_id=doc.id, item_no=str(row["item_no"] or ""), part_number=row["part_number"], name=row["name"],
            qty=float(qty) if isinstance(qty, (int, float)) else None, material=row["material"],
            parent_item_no=row["parent_item_no"], level=row["level"], sheet_index=row["sheet_index"],
            bbox=_nb(row["bbox"], dims, row["sheet_index"]), confidence=row["confidence"], source=row["source"],
            needs_review=row["confidence"] < REVIEW_BELOW or i in ai["needs_review_rows"]))

    for c in co["callouts"]:
        db.add(Callout(document_id=doc.id, kind=c["kind"], text=c["text"], nominal=c["nominal"],
                       tol_plus=c["tol_plus"], tol_minus=c["tol_minus"], critical=c["critical"],
                       sheet_index=c["sheet_index"], bbox=_nb(c["bbox"], dims, c["sheet_index"]),
                       confidence=c["confidence"], source=c["source"]))
    db.flush()
    applied, skipped = reapply_corrections(db, doc.id)
    if applied or skipped:
        ctx.messages.append(f"persist: re-applied {applied} manual correction(s), {skipped} no longer matched")

    doc.page_count = ing["page_count"]
    doc.status = "done"
    doc.meta = {**(doc.meta or {}), "text_source": sorted(set(sources.values())),
                "ai": {"status": ai["status"], "notes": ai["notes"]}}
    db.commit()
    return {"sheets": len(ing["sheets"]), "title_block": len(fields), "bom": len(bom["rows"]),
            "callouts": len(co["callouts"]), "corrections_reapplied": applied, "corrections_unmatched": skipped}


# ------------------------------------------------------------------------------------------------------------
# Diff steps: metadata -> visual -> finalize (the comparisons themselves live in pipeline/diff.py)
# ------------------------------------------------------------------------------------------------------------
VECTOR_KINDS = ("pdf", "svg")


def _doc_rows(db, doc_id):
    title = [{"field": f.field, "value": f.value, "needs_review": f.needs_review, "sheet_index": f.sheet_index,
              "bbox": f.bbox} for f in db.scalars(select(TitleBlockField).where(TitleBlockField.document_id == doc_id))]
    bom = [{"item_no": b.item_no, "part_number": b.part_number, "name": b.name, "qty": b.qty, "material": b.material,
            "needs_review": b.needs_review, "sheet_index": b.sheet_index, "bbox": b.bbox}
           for b in db.scalars(select(BomItem).where(BomItem.document_id == doc_id).order_by(BomItem.id))]
    callouts = [{"text": c.text, "kind": c.kind, "critical": c.critical, "sheet_index": c.sheet_index,
                 "bbox": c.bbox, "source": c.source}
                for c in db.scalars(select(Callout).where(Callout.document_id == doc_id).order_by(Callout.id))]
    sheets = {s.index: s for s in db.scalars(select(Sheet).where(Sheet.document_id == doc_id))}
    return title, bom, callouts, sheets


def _diff_docs(ctx, db):
    d = db.get(Diff, ctx.diff_id)
    return d, db.get(Document, d.doc_a_id), db.get(Document, d.doc_b_id)


def _both_vector(a, b, sa, sb):
    return (a.kind in VECTOR_KINDS and b.kind in VECTOR_KINDS and sa.text_source == "vector"
            and sb.text_source == "vector" and abs(sa.width - sb.width) <= 1 and abs(sa.height - sb.height) <= 1)


def step_diff_metadata(ctx, db):
    d, a, b = _diff_docs(ctx, db)
    if a.kind == "mesh":
        return {"kind": "mesh", "mesh": differ.mesh_property_deltas(a.meta["mesh"], b.meta["mesh"])}
    ta, ba, ca, sa = _doc_rows(db, a.id)
    tb, bb, cb, sb = _doc_rows(db, b.id)
    out = {"kind": "drawing",
           "title_block": differ.diff_title_block(ta, tb, order=list(LABELS)),
           "bom": differ.diff_bom(ba, bb),
           "callouts": differ.diff_texts(ca, cb, same_kind=True),
           "callouts_uncertain": any(c["source"] == "ocr" for c in ca + cb),
           "text": {"modified": [], "moved": [], "added": [], "removed": []}}
    other_a, other_b = [], []
    for i in sorted(set(sa) & set(sb)):
        if not _both_vector(a, b, sa[i], sb[i]):
            continue                      # free text on scans is too noisy to compare word by word
        for rows, segs_out, doc, sheet in ((ta + ba + ca, other_a, a, sa[i]), (tb + bb + cb, other_b, b, sb[i])):
            # Title-block fields count on every sheet (each sheet repeats the title block in the same place).
            covered = [r["bbox"] for r in rows if r["bbox"] and (r["sheet_index"] == i or "field" in r)]
            segs_out += differ.other_text(load_sheet(doc.id, i)["segments"], i, sheet.width, sheet.height, covered)
    if other_a or other_b:
        out["text"] = differ.diff_texts(other_a, other_b, same_kind=False)
    return out


def _gray(path):
    import cv2
    import numpy as np
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)


def step_diff_visual(ctx, db):
    d, a, b = _diff_docs(ctx, db)
    if a.kind == "mesh":
        return {"mesh": differ.mesh_surface_diff(a.stored_path, b.stored_path)}
    sa = {s.index: s for s in db.scalars(select(Sheet).where(Sheet.document_id == a.id))}
    sb = {s.index: s for s in db.scalars(select(Sheet).where(Sheet.document_id == b.id))}
    regions, raster = [], {}
    for i in sorted(set(sa) & set(sb)):
        if _both_vector(a, b, sa[i], sb[i]):
            tok_a = vector_items(a.stored_path, i) + differ.text_tokens(load_sheet(a.id, i)["segments"])
            tok_b = vector_items(b.stored_path, i) + differ.text_tokens(load_sheet(b.id, i)["segments"])
            found = differ.vector_sheet_diff(tok_a, tok_b, sa[i].width, sa[i].height)
        else:
            found, raster[str(i)] = differ.raster_sheet_diff(_gray(sa[i].image_path), _gray(sb[i].image_path))
        regions += [{**r, "sheet_index": i} for r in found]
    return {"regions": regions, "raster": raster,
            "sheets": {"added": sorted(set(sb) - set(sa)), "removed": sorted(set(sa) - set(sb))}}


def step_diff_finalize(ctx, db):
    d, a, b = _diff_docs(ctx, db)
    meta, visual = ctx.load("metadata"), ctx.load("visual")
    result = {"doc_a": {"id": a.id, "filename": a.filename, "revision": a.revision_label},
              "doc_b": {"id": b.id, "filename": b.filename, "revision": b.revision_label}}
    if meta["kind"] == "mesh":
        result.update(kind="mesh", mesh={**meta["mesh"], **visual["mesh"]})
    else:
        result.update({k: meta[k] for k in ("kind", "title_block", "bom", "callouts", "callouts_uncertain", "text")})
        result.update(regions=visual["regions"], sheets=visual["sheets"], raster=visual["raster"])
    result["summary"] = differ.summarize(result)
    d.result, d.status = result, "done"
    db.commit()
    return {"summary": result["summary"]}


STEP_FUNCS = {"ingest": step_ingest, "title_block": step_title_block, "bom": step_bom, "callouts": step_callouts,
              "ai_assist": step_ai_assist, "mesh": step_mesh, "persist": step_persist,
              "metadata": step_diff_metadata, "visual": step_diff_visual, "finalize": step_diff_finalize}


# ------------------------------------------------------------------------------------------------------------
# Re-applying manual corrections after reprocessing
# ------------------------------------------------------------------------------------------------------------
ENTITY_MODELS = {"title_block": TitleBlockField, "bom": BomItem, "callout": Callout}
DELETED = "__deleted__"        # Correction.field value that records a deleted row


def _find_row(db, doc_id, entity_type, key):
    model = ENTITY_MODELS.get(entity_type)
    if model is TitleBlockField:
        return db.scalar(select(model).where(model.document_id == doc_id, model.field == key))
    if model is BomItem:
        return db.scalar(select(model).where(model.document_id == doc_id, model.item_no == key))
    if model is Callout:
        sheet, _, text = key.partition(":")
        return db.scalar(select(model).where(model.document_id == doc_id, model.sheet_index == int(sheet),
                                             model.text == text))
    return None


def coerce_value(model, field, text):
    """Correction values are stored as text; convert to the column's type."""
    kind = getattr(model, field).type.python_type
    if text is None or text == "":
        return None
    if kind is bool:
        return str(text).strip().lower() in ("1", "true", "yes", "y")
    if kind in (int, float):
        return kind(float(text))
    return str(text)


def reapply_corrections(db, doc_id: int):
    """Replay this document's corrections (oldest first) onto its current rows. Returns (applied, unmatched)."""
    applied = skipped = 0
    corrections = db.scalars(select(Correction).where(Correction.document_id == doc_id)
                             .order_by(Correction.created_at, Correction.id)).all()
    for c in corrections:
        row = _find_row(db, doc_id, c.entity_type, c.entity_key) if c.entity_key else None
        if c.field == DELETED and row is not None:          # an audited row deletion: delete it again
            db.delete(row)
            db.flush()
            applied += 1
            continue
        if row is None and c.entity_type == "title_block" and c.field == "value" and c.entity_key:
            row = TitleBlockField(document_id=doc_id, field=c.entity_key, sheet_index=0, bbox=None)
            db.add(row)                                     # a title field a human added by hand
        if row is None or not hasattr(type(row), c.field):
            skipped += 1
            continue
        model = type(row)
        setattr(row, c.field, coerce_value(model, c.field, c.new_value))
        if model is BomItem and c.field == "item_no":
            row.parent_item_no = row.item_no.rsplit(".", 1)[0] if "." in row.item_no else None
            row.level = row.item_no.count(".")
        row.source, row.confidence = "manual", 1.0
        if hasattr(row, "needs_review"):
            row.needs_review = False
        db.flush()
        applied += 1
    return applied, skipped


# ------------------------------------------------------------------------------------------------------------
# Runner
# ------------------------------------------------------------------------------------------------------------
def _log(job: Job, message: str) -> None:
    log.info("job %s: %s", job.id, message)
    job.log = ((job.log or []) + [{"time": utcnow().isoformat(timespec="seconds"), "message": message}])[-LOG_KEEP:]


def enqueue(db, kind: str, document_id=None, diff_id=None) -> Job:
    job = Job(kind=kind, document_id=document_id, diff_id=diff_id, status="queued", checkpoints=[], log=[])
    db.add(job)
    db.flush()
    _log(job, "queued")
    db.commit()
    return job


def claim_next():
    """Atomically take the oldest due job. Returns its id, or None if nothing is due."""
    with SessionLocal() as db:
        now = utcnow()
        candidates = db.scalars(
            select(Job.id).where((Job.status == "queued") |
                                 ((Job.status == "retry_wait") & (Job.next_run_at <= now)))
            .order_by(Job.id).limit(5)).all()
        for job_id in candidates:
            res = db.execute(update(Job).where(Job.id == job_id, Job.status.in_(("queued", "retry_wait")))
                             .values(status="running", updated_at=now))
            db.commit()
            if res.rowcount == 1:
                return job_id
    return None


def run_job(job_id: int) -> str:
    """Run the remaining steps of one (already claimed) job. Returns the job's final status for this run."""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        if job.kind == "diff":
            owner = db.get(Diff, job.diff_id) if job.diff_id else None
            steps, ctx = STEPS["diff"], (Ctx(job.id, diff=owner) if owner else None)
        else:
            owner = db.get(Document, job.document_id) if job.document_id else None
            steps = STEPS["mesh" if owner and owner.kind == "mesh" else "extract"]
            ctx = Ctx(job.id, doc=owner) if owner else None
        if job.kind not in ("extract", "diff") or owner is None:
            job.status, job.error = "failed", f"job {job.kind}: nothing to work on (unknown kind or deleted target)"
            _log(job, job.error)
            db.commit()
            return job.status

        owner.status = "processing"
        _log(job, f"started (attempts so far: {job.attempts})")
        db.commit()
        try:
            for name in steps:
                if name in (job.checkpoints or []):
                    if (ctx.dir / f"{name}.json").exists():
                        continue
                    # Checkpoint recorded but its file is gone (e.g. work folder cleaned): just redo the step.
                    job.checkpoints = [c for c in job.checkpoints if c != name]
                    _log(job, f"checkpoint file for {name} missing: re-running it")
                job.current_step = name
                db.commit()
                t0 = time.perf_counter()
                result = STEP_FUNCS[name](ctx, db)
                ctx.save(name, result)
                job = db.get(Job, job_id)
                job.checkpoints = list(job.checkpoints or []) + [name]
                for m in ctx.messages:
                    _log(job, m)
                ctx.messages.clear()
                _log(job, f"step {name} done in {time.perf_counter() - t0:.1f}s")
                db.commit()
            job.status, job.current_step, job.error, job.next_run_at = "done", None, None, None
            _log(job, "done")
            db.commit()
        except llm.RateLimited as e:
            db.rollback()
            job = db.get(Job, job_id)
            job.status = "retry_wait"
            job.next_run_at = utcnow() + timedelta(seconds=e.retry_after)
            job.error = str(e)
            _log(job, f"rate limited at step {job.current_step}: waiting {e.retry_after:.0f}s (not a failure)")
            db.commit()
        except Exception as e:  # noqa: BLE001 - any step error is recorded on the job
            db.rollback()
            job = db.get(Job, job_id)
            owner = db.get(Diff, job.diff_id) if job.kind == "diff" else db.get(Document, job.document_id)
            job.attempts = (job.attempts or 0) + 1
            job.error = f"{e.__class__.__name__}: {e}"
            log.debug("job %s failed:\n%s", job_id, traceback.format_exc())
            if job.attempts >= config.JOB_MAX_ATTEMPTS:
                job.status = "failed"
                if owner is not None:
                    owner.status = "failed"
                _log(job, f"failed at step {job.current_step} ({job.error}); no attempts left")
            else:
                delay = min(ERROR_BACKOFF_MAX, ERROR_BACKOFF_BASE * 2 ** (job.attempts - 1))
                job.status = "retry_wait"
                job.next_run_at = utcnow() + timedelta(seconds=delay)
                _log(job, f"error at step {job.current_step} ({job.error}); attempt {job.attempts}/"
                          f"{config.JOB_MAX_ATTEMPTS}, retrying in {delay}s")
            db.commit()
        return job.status


def recover_stale() -> int:
    """Jobs left 'running' by a crash go back to 'queued'. Their checkpoints let them resume. Returns the count."""
    with SessionLocal() as db:
        stale = db.scalars(select(Job).where(Job.status == "running")).all()
        for job in stale:
            job.status = "queued"
            _log(job, f"recovered after restart (was running step {job.current_step})")
        db.commit()
        return len(stale)


def run_pending_once() -> int:
    """Run every job that is due right now (used by tests and the worker loop). Returns how many runs happened."""
    count = 0
    while (job_id := claim_next()) is not None:
        run_job(job_id)
        count += 1
    return count


# ------------------------------------------------------------------------------------------------------------
# Worker thread
# ------------------------------------------------------------------------------------------------------------
_stop = threading.Event()
_thread = None


def _loop(poll: float) -> None:
    while not _stop.is_set():
        try:
            run_pending_once()
        except Exception:  # noqa: BLE001 - keep the worker alive whatever happens
            log.exception("worker loop error")
        _stop.wait(poll)


def start_worker(poll: float = 1.0) -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(poll,), name="job-worker", daemon=True)
    _thread.start()


def stop_worker(timeout: float = 10.0) -> None:
    _stop.set()
    if _thread:
        _thread.join(timeout)


if __name__ == "__main__":
    from app.db import init_db

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    init_db()
    print(f"recovered {recover_stale()} stale job(s); worker running, Ctrl+C to stop")
    try:
        _loop(1.0)
    except KeyboardInterrupt:
        pass
