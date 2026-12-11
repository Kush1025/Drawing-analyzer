"""Public-demo seeding: put the sample drawings (and their A -> B diffs) into the database, already processed.

Why: Render's free tier wipes the disk whenever the service sleeps, and it has only 0.1 CPU. Processing the samples
on every wake would make a visitor wait minutes. So the Docker image does it once, at BUILD time:

    python -m app.demo --build        (run by the Dockerfile with DATA_DIR=/app/data, the runtime path)

That uploads every sample through the same code as the API (``main.create_document``), runs all jobs synchronously,
creates the diffs (``main.start_diff``), runs those too, checks everything is ``done``, and closes SQLite cleanly
(WAL checkpoint, no leftover -wal/-shm files). The finished database, uploads, renders and checkpoints become part
of the image, so every wake starts with ready results.

At runtime (DEMO_MODE=1) ``start_seeding()`` runs the same seeders in a background thread as a fallback. Seeding is
idempotent: each sample is marked ``meta["seeded"] = <its path under samples/>`` and each pair gets one diff, so on
a pre-seeded image the fallback finds everything and creates no jobs at all. It only does real work if the image
was built without seeding (DEMO_SEED=0).

Seeded documents can't be deleted in demo mode (main.delete_document answers 403).
"""
import argparse
import sqlite3
import sys
import threading
import time
from pathlib import Path

from sqlalchemy import func, select, text

from app import config, jobs
from app.db import SessionLocal, engine, init_db
from app.models import Diff, Document, Job

# (label, Rev A, Rev B), paths relative to samples/. Vector pairs first: they are quick, so a fallback seeding at
# runtime shows results early.
PAIRS = [
    ("bracket", "bracket_revA.pdf", "bracket_revB.pdf"),
    ("floor plan", "floorplan_revA.svg", "floorplan_revB.svg"),
    ("block (3D)", "block_revA.stl", "block_revB.stl"),
    ("FloorPlanCAD 0000-0009", "floorplancad/0000-0009_revA.png", "floorplancad/0000-0009_revB.png"),
]
SCAN_PAIRS = [("bracket scan", "bracket_revA_scan.png", "bracket_revB_scan.png")]
BUSY = ("queued", "running", "retry_wait")


def demo_pairs() -> list:
    return PAIRS + (SCAN_PAIRS if config.DEMO_INCLUDE_SCANS else [])


def seeded_docs(db) -> dict:
    """{sample path: Document} for documents created by the seeder."""
    return {d.meta["seeded"]: d for d in db.scalars(select(Document)) if (d.meta or {}).get("seeded")}


def seed_documents(db) -> list:
    """Upload every demo sample that isn't in the database yet. Returns the new documents (none if all exist)."""
    from app.main import create_document
    have = seeded_docs(db)
    created = []
    for _label, *files in demo_pairs():
        for rel in files:
            if rel in have:
                continue
            with open(config.SAMPLES_DIR / rel, "rb") as f:
                doc, _job = create_document(db, f, Path(rel).name, meta={"seeded": rel})
            created.append(doc)
    return created


def seed_diffs(db) -> list:
    """Create the A -> B diff of every pair whose two documents are done and that has no diff yet."""
    from app.main import start_diff
    have = seeded_docs(db)
    created = []
    for _label, rel_a, rel_b in demo_pairs():
        a, b = have.get(rel_a), have.get(rel_b)
        if not a or not b or a.status != "done" or b.status != "done":
            continue
        exists = db.scalar(select(Diff.id).where(Diff.doc_a_id == a.id, Diff.doc_b_id == b.id))
        if exists is None:
            created.append(start_diff(db, a, b)[0])
    return created


def _pairs_settled(db) -> bool:
    """True when every pair has a diff, or can't get one because a document failed."""
    have = seeded_docs(db)
    for _label, rel_a, rel_b in demo_pairs():
        a, b = have.get(rel_a), have.get(rel_b)
        if not a or not b:
            return False
        if "failed" in (a.status, b.status):
            continue
        if db.scalar(select(Diff.id).where(Diff.doc_a_id == a.id, Diff.doc_b_id == b.id)) is None:
            return False
    return True


# ------------------------------------------------------------------------------------------------------------
# Runtime fallback
# ------------------------------------------------------------------------------------------------------------
def start_seeding(poll: float = 2.0, give_up_after: float = 3 * 3600) -> threading.Thread:
    """Seed in a background thread so startup and the health check are never blocked. The worker thread does the
    processing; this thread only adds documents, then each pair's diff as soon as both documents are done."""
    def run():
        deadline = time.monotonic() + give_up_after
        with SessionLocal() as db:
            new = seed_documents(db)
        if new:
            print(f"demo: seeding {len(new)} sample document(s) at runtime (image was built without them)")
        while time.monotonic() < deadline:
            with SessionLocal() as db:
                for df in seed_diffs(db):
                    print(f"demo: queued diff {df.id}")
                if _pairs_settled(db):
                    return
            time.sleep(poll)

    t = threading.Thread(target=run, name="demo-seeder", daemon=True)
    t.start()
    return t


# ------------------------------------------------------------------------------------------------------------
# Build time
# ------------------------------------------------------------------------------------------------------------
def _drain(timeout: float) -> None:
    """Run jobs synchronously until none is queued, running or waiting to retry."""
    deadline = time.monotonic() + timeout
    while True:
        jobs.run_pending_once()
        with SessionLocal() as db:
            busy = db.scalar(select(func.count()).select_from(Job).where(Job.status.in_(BUSY)))
        if not busy:
            return
        if time.monotonic() > deadline:
            raise RuntimeError(f"{busy} job(s) still not finished after {timeout:.0f} s")
        time.sleep(1.0)                        # a job is in retry_wait: wait for its next_run_at


def job_count() -> int:
    with SessionLocal() as db:
        return db.scalar(select(func.count()).select_from(Job))


def close_db() -> None:
    """Fold the WAL into the main file and close every connection, so app.db is complete on its own (no -wal or
    -shm files to forget). If SQLite still leaves them, switch the file to journal_mode=DELETE; db.py turns WAL
    back on when the app connects at runtime."""
    with engine.connect() as conn:
        conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
    engine.dispose()
    db_file = Path(engine.url.database)
    if any(Path(f"{db_file}{s}").exists() for s in ("-wal", "-shm")):
        con = sqlite3.connect(db_file)
        con.execute("PRAGMA journal_mode=DELETE")
        con.close()


def leftover_wal_files() -> list:
    db_file = Path(engine.url.database)
    return [p.name for p in (Path(f"{db_file}-wal"), Path(f"{db_file}-shm")) if p.exists()]


def build(timeout: float = 3600) -> dict:
    """Seed and fully process the demo samples and their diffs, synchronously. Returns a report."""
    init_db()
    jobs.recover_stale()
    start_jobs = job_count()
    with SessionLocal() as db:
        seed_documents(db)
    _drain(timeout)
    with SessionLocal() as db:
        seed_diffs(db)
    _drain(timeout)
    new_jobs = job_count() - start_jobs

    with SessionLocal() as db:                 # self-check: a second run must find everything already there
        again = len(seed_documents(db)) + len(seed_diffs(db))
        docs = seeded_docs(db)
        report = {"new_jobs": new_jobs, "reseed_created": again, "documents": {}, "diffs": {}, "problems": []}
        for rel, d in sorted(docs.items()):
            ai = (d.meta or {}).get("ai") or {}
            report["documents"][rel] = d.status
            report.setdefault("ai", {})[rel] = (ai.get("status") or "-", "; ".join(ai.get("notes") or []))
            if d.status != "done":
                report["problems"].append(f"document {rel}: {d.status}")
            if not Path(d.stored_path).resolve().is_relative_to(config.DATA_DIR):
                report["problems"].append(f"document {rel}: stored outside DATA_DIR ({d.stored_path})")
        for label, rel_a, rel_b in demo_pairs():
            a, b = docs.get(rel_a), docs.get(rel_b)
            df = a and b and db.scalar(select(Diff).where(Diff.doc_a_id == a.id, Diff.doc_b_id == b.id))
            report["diffs"][label] = df.status if df else "missing"
            if not df or df.status != "done":
                report["problems"].append(f"diff {label}: {report['diffs'][label]}")
        if again:
            report["problems"].append(f"re-running the seeder created {again} more item(s)")
    return report


def _main(argv) -> int:
    ap = argparse.ArgumentParser(description="Seed the public demo's sample documents and diffs.")
    ap.add_argument("--build", action="store_true", help="seed and process everything now (Docker build step)")
    args = ap.parse_args(argv)
    if not args.build:
        ap.print_help()
        return 2
    sys.stdout.reconfigure(encoding="utf-8")
    t0 = time.monotonic()
    report = build()
    close_db()
    left = leftover_wal_files()
    if left:
        report["problems"].append(f"SQLite left {left} behind")
    print(f"demo seed into {config.DATA_DIR} ({time.monotonic() - t0:.0f} s, {report['new_jobs']} jobs run)")
    for rel, status in report["documents"].items():
        ai_status, notes = report.get("ai", {}).get(rel, ("-", ""))
        print(f"  document {rel:<36} {status:<6} AI: {ai_status}" + (f" ({notes})" if notes else ""))
    for label, status in report["diffs"].items():
        print(f"  diff     {label:<36} {status}")
    for p in report["problems"]:
        print(f"  PROBLEM: {p}")
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
