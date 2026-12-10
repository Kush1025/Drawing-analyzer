"""Job runner behaviour: rate limits are waits (not failures) and resume from checkpoints, real errors count toward
JOB_MAX_ATTEMPTS, crashed jobs are recovered, claiming is atomic. (Revision-diff tests are added in Phase 9.)

The LLM is always faked here: `llm.enabled` / `llm.get_client` are monkeypatched, so nothing leaves the machine."""
from datetime import timedelta

import pytest

from app import config, jobs
from app.db import SessionLocal
from app.models import Job
from app.pipeline import llm


class FakeLLM:
    """Raises RateLimited for the first `fail_times` calls, then answers like a provider would."""

    def __init__(self, fail_times):
        self.fail_times, self.calls, self.png_sizes = fail_times, 0, []

    def read_title_block(self, png, fields):
        self.calls += 1
        self.png_sizes.append(len(png))
        if self.calls <= self.fail_times:
            raise llm.RateLimited(30)
        return {"revision": "A", "scale": "1:1", "units": "MM"}

    def read_bom_rows(self, png):
        return []


@pytest.fixture
def fake_llm(monkeypatch):
    def install(fail_times):
        fake = FakeLLM(fail_times)
        monkeypatch.setattr(llm, "enabled", lambda: True)
        monkeypatch.setattr(llm, "get_client", lambda: fake)
        return fake
    return install


@pytest.fixture
def ingest_counter(monkeypatch):
    count = {"n": 0}
    real = jobs.STEP_FUNCS["ingest"]

    def counting(ctx, db):
        count["n"] += 1
        return real(ctx, db)
    monkeypatch.setitem(jobs.STEP_FUNCS, "ingest", counting)
    return count


def job_of(client, doc_id):
    return client.get(f"/api/documents/{doc_id}").json()["job"]


def make_due(job_id):
    with SessionLocal() as db:
        db.get(Job, job_id).next_run_at = jobs.utcnow() - timedelta(seconds=1)
        db.commit()


def test_rate_limit_waits_and_resumes_from_checkpoints(client, fake_llm, ingest_counter, upload_and_process):
    fake = fake_llm(fail_times=1)
    doc = upload_and_process("bracket_revA_scan.png")          # the scan has fields only an LLM can fill

    job = job_of(client, doc["id"])
    assert job["status"] == "retry_wait"
    assert job["checkpoints"] == ["ingest", "title_block", "bom", "callouts"]
    assert job["attempts"] == 0                                # a rate limit is not a failure
    assert job["next_run_at"]
    assert doc["status"] == "processing"
    assert jobs.run_pending_once() == 0                        # not due yet (next_run_at is ~30 s away)

    make_due(job["id"])
    jobs.run_pending_once()
    job = job_of(client, doc["id"])
    assert job["status"] == "done"
    assert job["checkpoints"] == jobs.STEPS["extract"]
    assert ingest_counter["n"] == 1                            # finished steps were not redone

    tb = {f["field"]: f for f in client.get(f"/api/documents/{doc['id']}").json()["title_block"]}
    assert (tb["revision"]["value"], tb["revision"]["source"], tb["revision"]["needs_review"]) == ("A", "llm", False)
    assert max(fake.png_sizes) < 2_000_000                     # a crop, not a whole sheet


def test_rate_limited_seven_times_still_done(client, fake_llm, ingest_counter, upload_and_process):
    fake = fake_llm(fail_times=7)                              # more than JOB_MAX_ATTEMPTS (6)
    doc = upload_and_process("bracket_revA_scan.png")
    for _ in range(20):
        job = job_of(client, doc["id"])
        if job["status"] != "retry_wait":
            break
        make_due(job["id"])
        jobs.run_pending_once()
    assert job["status"] == "done" and job["attempts"] == 0
    assert fake.calls == 8 and ingest_counter["n"] == 1
    assert config.JOB_MAX_ATTEMPTS < 7


def test_no_llm_marks_fields_for_review(client, samples):
    doc = samples["bracket_revA_scan.png"]
    assert doc["meta"]["ai"]["status"] == "skipped"
    tb = {f["field"]: f for f in doc["title_block"]}
    assert tb["revision"]["needs_review"]


def test_real_errors_count_until_failed(client, monkeypatch, upload_and_process):
    def broken(ctx, db):
        raise ValueError("simulated bug")
    monkeypatch.setitem(jobs.STEP_FUNCS, "bom", broken)
    doc = upload_and_process("floorplan_revA.svg")
    seen = []
    for _ in range(config.JOB_MAX_ATTEMPTS + 2):
        job = job_of(client, doc["id"])
        seen.append((job["status"], job["attempts"]))
        if job["status"] != "retry_wait":
            break
        make_due(job["id"])
        jobs.run_pending_once()
    assert seen[0] == ("retry_wait", 1)
    assert seen[-1] == ("failed", config.JOB_MAX_ATTEMPTS)
    assert "simulated bug" in job["error"]
    assert job["checkpoints"] == ["ingest", "title_block"]     # steps before the bug stayed done
    assert client.get(f"/api/documents/{doc['id']}").json()["status"] == "failed"

    monkeypatch.setitem(jobs.STEP_FUNCS, "bom", jobs.step_bom)  # bug "fixed": reprocessing now works
    assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 202
    jobs.run_pending_once()
    assert client.get(f"/api/documents/{doc['id']}").json()["status"] == "done"


def test_recover_stale_and_atomic_claim(client, samples):
    doc_id = samples["block_revA.stl"]["id"]
    with SessionLocal() as db:
        job = jobs.enqueue(db, "extract", document_id=doc_id)
        job.status, job.current_step, job.checkpoints = "running", "persist", ["mesh"]
        db.commit()
        job_id = job.id
    assert jobs.recover_stale() == 1
    first, second = jobs.claim_next(), jobs.claim_next()
    assert (first, second) == (job_id, None)                   # only one claimer wins
    assert jobs.run_job(job_id) == "done"


def test_reprocess_refused_while_busy(client, samples):
    doc_id = samples["block_revB.stl"]["id"]
    assert client.post(f"/api/documents/{doc_id}/reprocess").status_code == 202
    assert client.post(f"/api/documents/{doc_id}/reprocess").status_code == 409
    jobs.run_pending_once()
    assert job_of(client, doc_id)["status"] == "done"
