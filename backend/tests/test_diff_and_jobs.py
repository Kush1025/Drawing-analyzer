"""Job runner behaviour (rate limits are waits, not failures, and resume from checkpoints; real errors count toward
JOB_MAX_ATTEMPTS; crashed jobs are recovered; claiming is atomic) and revision diffs against expected.json.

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


# ============================================================================================================
# Revision diffs (Phase 9), checked against the "diff" sections of samples/expected.json
# ============================================================================================================
import importlib.util  # noqa: E402
from pathlib import Path  # noqa: E402

from app.pipeline import diff as differ  # noqa: E402

DIFF_PAIRS = {"bracket": ("bracket_revA.pdf", "bracket_revB.pdf"),
              "floorplan": ("floorplan_revA.svg", "floorplan_revB.svg"),
              "scan": ("bracket_revA_scan.png", "bracket_revB_scan.png"),
              "block": ("block_revA.stl", "block_revB.stl"),
              "mixed": ("bracket_revA.pdf", "bracket_revB_scan.png")}


def _generator():
    """The sample generator, for the positions of the holes that do NOT change (no regions may appear there)."""
    path = Path(__file__).resolve().parents[2] / "samples" / "generate_samples.py"
    spec = importlib.util.spec_from_file_location("generate_samples", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def create_diff(client, a_id, b_id):
    r = client.post("/api/diffs", json={"doc_a_id": a_id, "doc_b_id": b_id})
    assert r.status_code == 202, r.text
    jobs.run_pending_once()
    return client.get(f"/api/diffs/{r.json()['id']}").json()


@pytest.fixture(scope="session")
def diffs(client, samples):
    out = {}
    for key, (a, b) in DIFF_PAIRS.items():
        d = create_diff(client, samples[a]["id"], samples[b]["id"])
        assert d["status"] == "done", d["job"]
        out[key] = d["result"]
    return out


def overlaps(a, b) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def hit(regions, want, kinds):
    return [r for r in regions if r["sheet_index"] == want["sheet"] and r["kind"] in kinds
            and overlaps(r["bbox"], want["bbox"])]


def unchanged_holes():
    g = _generator()
    return [g.norm_bbox_pdf(x - 6, y - 6, x + 6, y + 6) for i, (x, y) in enumerate(g.hole_centres("A")) if i in (0, 2)]


def check_metadata_tb_bom(result, want):
    assert [(c["field"], c["old"], c["new"]) for c in result["title_block"]] == \
        [(c["field"], c["old"], c["new"]) for c in want["title_block"]]
    got_bom = result["bom"]
    assert {(c["item_no"], c["field"], c["old"], c["new"]) for c in got_bom["changed"]} == \
        {(c["item_no"], c["field"], c["old"], c["new"]) for c in want["bom"]["changed"]}
    assert [r["item_no"] for r in got_bom["added"]] == want["bom"]["added"]
    assert [r["item_no"] for r in got_bom["removed"]] == want["bom"]["removed"]


def test_diff_bracket_pdf(diffs, expected):
    res, want = diffs["bracket"], expected["bracket"]["diff"]
    check_metadata_tb_bom(res, want)
    co = res["callouts"]
    assert {(c["old"], c["new"], c["critical"]) for c in co["modified"]} == \
        {(c["old"], c["new"], c["critical"]) for c in want["callouts"]["modified"]}
    assert {c["text"] for c in co["added"]} == set(want["callouts"]["added"])
    assert {c["text"] for c in co["removed"]} == set(want["callouts"]["removed"])
    assert {c["old"] for c in co["moved"]} == set(want["callouts"]["moved"])
    assert res["text"]["modified"] == []                    # title-block text on sheet 2 is not double-counted

    regions = res["regions"]
    assert all(r["method"] == "vector" for r in regions)
    # Agreed test design: the chamfer strip and the right edge may be "removed" or "modified", because a top edge
    # redrawn longer where the chamfers were is honestly both a removal and an addition.
    allowed = {"moved": {"moved"}, "added": {"added"}, "removed": {"removed", "modified"},
               "modified": {"removed", "modified"}}
    for w in want["geometry_regions"]:
        assert hit(regions, w, allowed[w["kind"]]), w["what"]
    for hole in unchanged_holes():                          # holes 1 and 3 do not change
        assert not [r for r in regions if r["sheet_index"] == 0 and overlaps(r["bbox"], hole)]
    assert len(regions) <= 40
    assert "Critical callout changed: 4X Ø12.00 H7 → 4X Ø12.00 H8" in res["summary"]
    assert "BOM item 3 (SC-M6): qty 4 → 6" in res["summary"]


def test_diff_floorplan(diffs, expected):
    res, want = diffs["floorplan"], expected["floorplan"]["diff"]
    check_metadata_tb_bom(res, want)
    assert [(c["old"], c["new"]) for c in res["text"]["modified"]] == \
        [(c["old"], c["new"]) for c in want["text"]["modified"]]
    for w in want["geometry_regions"]:
        assert hit(res["regions"], w, {w["kind"]}), w["what"]


def test_diff_scans(diffs, expected):
    res, want = diffs["scan"], expected["bracket_scan"]["diff"]
    got_bom = res["bom"]
    assert {(c["item_no"], c["field"], c["old"], c["new"]) for c in got_bom["changed"]} == \
        {(c["item_no"], c["field"], c["old"], c["new"]) for c in want["bom"]["changed"]}
    assert [r["item_no"] for r in got_bom["added"]] == want["bom"]["added"]
    assert [r["item_no"] for r in got_bom["removed"]] == want["bom"]["removed"]
    assert ("date", "2026-01-15", "2026-03-02") in [(c["field"], c["old"], c["new"]) for c in res["title_block"]]
    assert all(c["uncertain"] for c in res["callouts"]["modified"] + res["callouts"]["added"])

    regions = res["regions"]
    assert all(r["method"] == "raster" for r in regions)
    # Pixels can't tell "moved" from "removed + added", and a leader line touching an edge joins their blobs,
    # so on scans a region may also be reported as "modified", and a moved shape as "removed" + "added".
    for w in want["geometry_regions"]:
        kinds = {w["kind"], "modified"} | ({"added", "removed"} if w["kind"] == "moved" else set())
        assert hit(regions, w, kinds), w["what"]
    for hole in unchanged_holes():
        assert not [r for r in regions if overlaps(r["bbox"], hole)]
    assert len(regions) <= 25                               # scan noise does not become regions


def test_diff_vector_pdf_against_scan(diffs, expected):
    res = diffs["mixed"]
    assert res["regions"] and all(r["method"] == "raster" for r in res["regions"])
    assert res["sheets"] == {"added": [], "removed": [1]}   # the scan has one page, the PDF two
    for w in expected["bracket"]["diff"]["geometry_regions"]:
        if w["what"] in ("slot", "hole 2 (old position)", "hole 2 (new position)"):
            assert hit(res["regions"], w, {"added", "removed", "modified", "moved"}), w["what"]


def test_diff_meshes(diffs, expected):
    mesh, want = diffs["block"]["mesh"], expected["block"]["diff"]
    assert mesh["extents_delta"] == pytest.approx(want["extents_delta"], abs=1e-6)
    assert mesh["volume_delta"] == pytest.approx(want["volume_delta"], rel=1e-3)
    tol = mesh["tolerance"] + 1e-6
    for w in want["added_regions_3d"]:                      # touching additions may come out as one box
        (x0, y0, z0), (x1, y1, z1) = w["bounds"]
        assert any(g["bounds"][0][0] <= x0 + tol and g["bounds"][0][1] <= y0 + tol and g["bounds"][0][2] <= z0 + tol
                   and g["bounds"][1][0] >= x1 - tol and g["bounds"][1][1] >= y1 - tol
                   and g["bounds"][1][2] >= z1 - tol for g in mesh["added_regions_3d"]), w["what"]
    assert any("volume +64,704.8" in line for line in diffs["block"]["summary"])


def test_diff_api_rules(client, samples):
    pdf, stl = samples["bracket_revA.pdf"]["id"], samples["block_revA.stl"]["id"]
    assert client.post("/api/diffs", json={"doc_a_id": pdf, "doc_b_id": stl}).status_code == 422
    assert client.post("/api/diffs", json={"doc_a_id": pdf, "doc_b_id": pdf}).status_code == 422
    assert client.post("/api/diffs", json={"doc_a_id": pdf, "doc_b_id": 999999}).status_code == 404
    assert client.get("/api/diffs/999999").status_code == 404
    from conftest import upload
    pending = upload(client, "floorplan_revB.svg", process=False)        # queued, not processed yet
    r = client.post("/api/diffs", json={"doc_a_id": samples["floorplan_revA.svg"]["id"], "doc_b_id": pending["id"]})
    assert r.status_code == 409 and "not processed" in r.json()["detail"]
    jobs.run_pending_once()


def test_diff_job_is_checkpointed(client, samples, monkeypatch):
    d = create_diff(client, samples["floorplan_revA.svg"]["id"], samples["floorplan_revB.svg"]["id"])
    assert d["job"]["checkpoints"] == ["metadata", "visual", "finalize"]
    assert all((config.WORK_DIR / f"job_{d['job']['id']}" / f"{s}.json").exists() for s in jobs.STEPS["diff"])
    calls = []
    for step in jobs.STEPS["diff"]:
        monkeypatch.setitem(jobs.STEP_FUNCS, step, lambda ctx, db, s=step: calls.append(s))
    assert jobs.run_job(d["job"]["id"]) == "done" and calls == []           # every step already checkpointed
    listed = {x["id"]: x for x in client.get("/api/diffs").json()}
    assert listed[d["id"]]["summary"] == d["result"]["summary"] and "result" not in listed[d["id"]]


def test_deleting_a_document_deletes_its_diffs(client, upload_and_process):
    a, b = upload_and_process("floorplan_revA.svg"), upload_and_process("floorplan_revB.svg")
    d = create_diff(client, a["id"], b["id"])
    work = config.WORK_DIR / f"job_{d['job']['id']}"
    assert work.exists()
    row = a["bom"][0]
    client.patch(f"/api/bom/{row['id']}", json={"changes": {"qty": 7}, "user": "dave"})

    r = client.delete(f"/api/documents/{a['id']}")
    assert r.status_code == 200 and r.json()["diffs_deleted"] == [d["id"]]
    assert client.get(f"/api/diffs/{d['id']}").status_code == 404
    assert d["id"] not in [x["id"] for x in client.get("/api/diffs").json()]
    assert not work.exists()
    with SessionLocal() as db:
        assert db.get(Job, d["job"]["id"]) is None
    assert client.get(f"/api/documents/{b['id']}").json()["status"] == "done"   # the other revision is untouched
    assert len(client.get("/api/corrections", params={"document_id": a["id"]}).json()) == 1  # audit stays


def test_ocr_noise_is_not_a_change():
    assert differ.ocr_same("4. ANODIZE CLEAR PER MiIL-A-8625 TYPE il.", "4. ANODIZE CLEAR PER MIL-A-8625 TYPE II.")
    assert differ.ocr_same("80.00 ±0.10", "80.00 +0.10")
    assert not differ.ocr_same("TORQUE SCREWS TO 10 NM.", "TORQUE SCREWS TO 12 NM.")       # digits always count
    assert differ.norm_key("BRK. 100") == differ.norm_key("brk-100")
    assert differ.norm_item("2.1") != differ.norm_item("21")
    bom = differ.diff_bom([{"item_no": "1", "part_number": "BRK. 100", "name": "PLATE", "qty": 1.0, "material": "AL"}],
                          [{"item_no": "1", "part_number": "BRK-100", "name": "plate", "qty": 1, "material": "AL"}])
    assert bom == {"changed": [], "added": [], "removed": []}
