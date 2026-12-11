"""Extraction results (through the API) checked against samples/expected.json, plus the API around them:
traceability of every row, BOM queries, corrections with audit trail, reprocess, delete and frontend fallback."""
import pytest

from app import main

SOURCES = {"vector", "ocr", "llm", "manual"}


def by_field(doc):
    return {f["field"]: f for f in doc["title_block"]}


def bom_tuples(doc):
    return [(r["item_no"], r["part_number"], r["name"], r["qty"], r["material"], r["parent_item_no"], r["level"])
            for r in doc["bom"]]


def expected_bom(rows):
    return [(r["item_no"], r["part_number"], r["name"], r["qty"], r["material"], r["parent"], r["level"])
            for r in rows]


# ---------------------------------------------------------------------------------------------- title block
@pytest.mark.parametrize("rev", ["A", "B"])
def test_title_block_vector_pdf(samples, expected, rev):
    got = by_field(samples[expected["bracket"]["files"][rev]])
    for field, value in expected["bracket"]["title_block"][rev][0].items():
        assert got[field]["value"] == value, field
        assert got[field]["source"] == "vector" and not got[field]["needs_review"]


@pytest.mark.parametrize("rev", ["A", "B"])
def test_title_block_svg(samples, expected, rev):
    got = by_field(samples[expected["floorplan"]["files"][rev]])
    for field, value in expected["floorplan"]["title_block"][rev].items():
        assert got[field]["value"] == value, field
    assert got["material"]["value"] != expected["floorplan"]["title_block_material_is_not"]


@pytest.mark.parametrize("rev", ["A", "B"])
def test_title_block_scan(samples, expected, rev):
    """OCR can't read everything: what it is confident about must be right; every required field still has a row
    (missing ones are empty and flagged for review, since no LLM is configured in tests)."""
    got = by_field(samples[expected["bracket_scan"]["files"][rev]])
    want = expected["bracket_scan"]["title_block"][rev]
    confident = [f for f in got.values() if not f["needs_review"]]
    assert len(confident) >= 4
    for f in confident:
        assert f["value"] == want[f["field"]], f
    for name in ("part_number", "revision", "material", "scale", "units", "author", "date"):
        assert name in got
        assert got[name]["value"] or got[name]["needs_review"]


# ---------------------------------------------------------------------------------------------- BOM
@pytest.mark.parametrize("group,rev", [("bracket", "A"), ("bracket", "B"), ("floorplan", "A"), ("floorplan", "B"),
                                       ("bracket_scan", "A"), ("bracket_scan", "B")])
def test_bom_rows(samples, expected, group, rev):
    doc = samples[expected[group]["files"][rev]]
    want_rows = expected[group]["bom"][rev]
    assert bom_tuples(doc) == expected_bom(want_rows)


def test_bom_qty_found_when_header_is_misread(expected, monkeypatch):
    """CI regression: Tesseract 5.5 on Linux misreads the scan's "QTY" header, so that column is unnamed.
    Here the header name is hidden on purpose; the unnamed column's cells must be re-read and promoted to QTY."""
    from conftest import SAMPLES
    from app.pipeline import bom
    from app.pipeline.ingest import ingest, load_sheet

    for name in ("QTY", "QUANTITY"):
        monkeypatch.delitem(bom._NAME_TO_COL, name)
    path = SAMPLES / expected["bracket_scan"]["files"]["A"]
    summary = ingest(path, "qty_header_misread")
    result = bom.extract_bom([load_sheet("qty_header_misread", s["index"]) for s in summary["sheets"]],
                             source_path=path)
    assert "qty" in result["tables"][0]["columns"]
    assert [(r["item_no"], r["qty"]) for r in result["rows"]] == \
        [(r["item_no"], r["qty"]) for r in expected["bracket_scan"]["bom"]["A"]]


# ---------------------------------------------------------------------------------------------- callouts
@pytest.mark.parametrize("rev", ["A", "B"])
def test_callouts_present(samples, expected, rev):
    got = samples[expected["bracket"]["files"][rev]]["callouts"]
    for want in expected["bracket"]["callouts"][rev]:
        match = [c for c in got if c["text"] == want["text"] and c["sheet_index"] == want["sheet"]]
        assert match, f"missing callout {want['text']}"
        c = match[0]
        assert c["kind"] == want["kind"], want["text"]
        assert c["critical"] == want["critical"], want["text"]
        for key in ("nominal", "tol_plus", "tol_minus"):
            if key in want:
                assert c[key] == pytest.approx(want[key]), (want["text"], key)
    texts = {c["text"] for c in got}
    assert not texts & set(expected["bracket"]["not_callouts"])


def test_rotated_text_and_gdt_frame(samples, expected):
    doc = samples[expected["bracket"]["files"]["A"]]
    rot = expected["bracket"]["rotated_text"]
    assert any(c["text"] == rot["text"] and c["sheet_index"] == rot["sheet"] for c in doc["callouts"])
    gdt = expected["bracket"]["gdt_frame"]
    frame = [c for c in doc["callouts"] if c["text"] == gdt["text"]]
    assert frame and frame[0]["kind"] == "gdt" and frame[0]["critical"]
    assert frame[0]["tol_plus"] == pytest.approx(gdt["tolerance"])
    x0, y0, x1, y1 = frame[0]["bbox"]
    assert x1 > x0 and y1 > y0                    # one box around the whole stitched frame


def test_no_callouts_on_floor_plan(samples, expected):
    assert samples[expected["floorplan"]["files"]["A"]]["callouts"] == []


# ---------------------------------------------------------------------------------------------- traceability
def test_every_row_is_traceable(samples):
    for name, doc in samples.items():
        rows = doc["title_block"] + doc["bom"] + doc["callouts"]
        if doc["kind"] == "mesh":
            assert rows == []
            continue
        assert len(doc["sheets"]) == doc["page_count"] >= 1
        for r in rows:
            assert 0 <= r["sheet_index"] < doc["page_count"], (name, r)
            assert r["source"] in SOURCES, (name, r)
            assert 0.0 <= r["confidence"] <= 1.0, (name, r)
            if r["bbox"] is None:                 # only the "missing field" placeholders have no box
                assert r.get("field") and r["value"] is None and r["needs_review"], (name, r)
                continue
            x0, y0, x1, y1 = r["bbox"]
            assert 0 <= x0 <= x1 <= 1 and 0 <= y0 <= y1 <= 1, (name, r)


# ---------------------------------------------------------------------------------------------- mesh
@pytest.mark.parametrize("rev", ["A", "B"])
def test_mesh_properties(samples, expected, rev):
    mesh = samples[f"block_rev{rev}.stl"]["meta"]["mesh"]
    want = expected["block"]["mesh"][rev]
    assert mesh["extents"] == pytest.approx(want["extents"], abs=1e-6)
    for corner, want_corner in zip(mesh["bounds"], want["bounds"]):      # approx can't compare nested lists
        assert corner == pytest.approx(want_corner, abs=1e-6)
    assert mesh["volume"] == pytest.approx(want["volume"], rel=1e-3)
    assert mesh["watertight"] is want["watertight"]


# ---------------------------------------------------------------------------------------------- BOM query
def _sample_rows(client, samples, **params):
    ids = {d["id"] for d in samples.values()}
    return [r for r in client.get("/api/bom", params=params).json() if r["document_id"] in ids]


def test_bom_query(client, samples):
    rows = _sample_rows(client, samples, min_qty=6)
    assert {(r["filename"], r["item_no"]) for r in rows if r["filename"].endswith(".pdf")} == \
        {("bracket_revB.pdf", "3"), ("bracket_revB.pdf", "4")}
    rows = _sample_rows(client, samples, material="steel 4140")
    assert {(r["filename"], r["item_no"]) for r in rows} == \
        {("bracket_revB.pdf", "2.1"), ("bracket_revB_scan.png", "2.1")}
    rows = _sample_rows(client, samples, q="washer")
    assert {r["filename"] for r in rows} == {"bracket_revA.pdf", "bracket_revB.pdf", "bracket_revA_scan.png",
                                             "bracket_revB_scan.png"}
    assert all(r["part_number"] == "WA-M6" for r in rows)
    rows = _sample_rows(client, samples, part_number="NT-M6", document_id=samples["bracket_revB.pdf"]["id"])
    assert [(r["item_no"], r["qty"], r["revision_label"]) for r in rows] == [("5", 2, "B")]


# ---------------------------------------------------------------------------------------------- corrections
def test_correction_creates_audit_row(client, upload_and_process):
    doc = upload_and_process("bracket_revA.pdf")
    row = next(r for r in doc["bom"] if r["item_no"] == "3")
    r = client.patch(f"/api/bom/{row['id']}", json={"changes": {"qty": "8", "material": "STEEL 10.9"},
                                                     "user": "alice", "reason": "ECO-42"})
    assert r.status_code == 200, r.text
    fixed = r.json()["row"]
    assert (fixed["qty"], fixed["material"], fixed["source"], fixed["confidence"]) == (8, "STEEL 10.9", "manual", 1.0)

    audit = client.get("/api/corrections", params={"document_id": doc["id"]}).json()
    assert len(audit) == 2
    qty = next(a for a in audit if a["field"] == "qty")
    assert (qty["user"], qty["old_value"], qty["new_value"], qty["previous_source"], qty["reason"],
            qty["entity_type"], qty["entity_id"], qty["entity_key"]) == \
        ("alice", "4.0", "8.0", "vector", "ECO-42", "bom", row["id"], "3")
    assert qty["created_at"]

    # same value again: nothing to record
    assert client.patch(f"/api/bom/{row['id']}", json={"changes": {"qty": 8}}).json()["corrections"] == []
    # only whitelisted fields; unknown entity; unknown row
    assert client.patch(f"/api/bom/{row['id']}", json={"changes": {"source": "vector"}}).status_code == 422
    assert client.patch(f"/api/bom/{row['id']}", json={"changes": {"qty": "many"}}).status_code == 422
    assert client.patch(f"/api/sheet/{row['id']}", json={"changes": {"x": 1}}).status_code == 404
    assert client.patch("/api/bom/999999", json={"changes": {"qty": 1}}).status_code == 404


def test_item_no_change_recomputes_hierarchy(client, upload_and_process):
    doc = upload_and_process("bracket_revA.pdf")
    row = next(r for r in doc["bom"] if r["item_no"] == "4")
    fixed = client.patch(f"/api/bom/{row['id']}", json={"changes": {"item_no": "3.1"}}).json()["row"]
    assert (fixed["parent_item_no"], fixed["level"]) == ("3", 1)


def test_corrections_survive_reprocess(client, upload_and_process):
    """Edit a title field and a callout, add a missing title field, delete a BOM row, then reprocess."""
    doc = upload_and_process("bracket_revA_scan.png")
    tb = by_field(doc)
    missing = next(f for f in ("revision", "scale", "units") if not tb[f]["value"] or tb[f]["needs_review"])
    if tb[missing]["value"]:
        client.patch(f"/api/title_block/{tb[missing]['id']}", json={"changes": {"value": "FIXED"}, "user": "bob"})
    else:
        r = client.post(f"/api/documents/{doc['id']}/title_block",
                        json={"field": missing, "value": "FIXED", "user": "bob"})
        assert r.status_code == 201, r.text
    client.patch(f"/api/title_block/{tb['material']['id']}", json={"changes": {"value": "AL 7075-T6"}})
    callout = next(c for c in doc["callouts"] if not c["critical"])      # so the edit is a real change
    client.patch(f"/api/callout/{callout['id']}", json={"changes": {"critical": True}})
    row = next(r for r in doc["bom"] if r["item_no"] == "4")
    r = client.delete(f"/api/bom/{row['id']}", params={"user": "bob", "reason": "duplicate"})
    assert r.status_code == 200 and r.json()["corrections"][0]["field"] == "__deleted__"
    n_audit = len(client.get("/api/corrections", params={"document_id": doc["id"]}).json())

    assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 202
    from app import jobs
    jobs.run_pending_once()
    again = client.get(f"/api/documents/{doc['id']}").json()
    assert again["status"] == "done"
    tb2 = by_field(again)
    assert (tb2[missing]["value"], tb2[missing]["source"], tb2[missing]["needs_review"]) == ("FIXED", "manual", False)
    assert (tb2["material"]["value"], tb2["material"]["source"]) == ("AL 7075-T6", "manual")
    assert "4" not in [r["item_no"] for r in again["bom"]]
    c2 = next(c for c in again["callouts"] if c["text"] == callout["text"] and c["sheet_index"] == callout["sheet_index"])
    assert c2["critical"] and c2["source"] == "manual"
    assert len(client.get("/api/corrections", params={"document_id": doc["id"]}).json()) == n_audit  # untouched


def test_add_field_rules(client, samples):
    doc_id = samples["bracket_revA.pdf"]["id"]
    assert client.post(f"/api/documents/{doc_id}/title_block",
                       json={"field": "revision", "value": "Z"}).status_code == 409     # already has a value
    assert client.post(f"/api/documents/{doc_id}/title_block",
                       json={"field": "colour", "value": "red"}).status_code == 422
    assert client.post("/api/documents/999999/title_block",
                       json={"field": "revision", "value": "Z"}).status_code == 404


# ---------------------------------------------------------------------------------------------- documents API
def test_document_endpoints(client, samples):
    doc = samples["bracket_revA.pdf"]
    listed = {d["id"]: d for d in client.get("/api/documents").json()}
    assert listed[doc["id"]]["job"]["status"] == "done"
    assert (doc["part_group"], doc["revision_label"], doc["kind"]) == ("bracket", "A", "pdf")
    assert doc["job"]["checkpoints"] == ["ingest", "title_block", "bom", "callouts", "ai_assist", "persist"]
    img = client.get(doc["sheets"][1]["image_url"])
    assert img.status_code == 200 and img.content[:8] == b"\x89PNG\r\n\x1a\n"
    orig = client.get(f"/api/documents/{doc['id']}/file")
    assert orig.status_code == 200 and orig.content[:5] == b"%PDF-"
    assert client.get(f"/api/documents/{doc['id']}/sheets/9/image").status_code == 404
    assert client.get("/api/documents/999999").status_code == 404
    assert client.get("/api/health").json()["ai"]["enabled"] is False


def test_upload_rejects_unknown_type(client):
    r = client.post("/api/documents", files={"file": ("notes.txt", b"hello")})
    assert r.status_code == 400 and ".txt" in r.json()["detail"]
    assert client.post("/api/documents", files={"file": ("empty.pdf", b"")}).status_code == 400


def test_delete_keeps_audit_rows(client, upload_and_process):
    from pathlib import Path

    from app import config
    doc = upload_and_process("floorplan_revA.svg")
    row = doc["bom"][0]
    client.patch(f"/api/bom/{row['id']}", json={"changes": {"qty": 5}, "user": "carol", "reason": "count"})
    stored = Path(config.UPLOAD_DIR).glob("*floorplan_revA.svg")
    stored_before = len(list(stored))

    assert client.delete(f"/api/documents/{doc['id']}").json() == {"deleted": doc["id"], "diffs_deleted": []}
    assert client.get(f"/api/documents/{doc['id']}").status_code == 404
    assert client.get("/api/bom", params={"document_id": doc["id"]}).json() == []
    assert not (config.RENDER_DIR / str(doc["id"])).exists()
    assert not (config.WORK_DIR / f"job_{doc['job']['id']}").exists()
    assert len(list(Path(config.UPLOAD_DIR).glob("*floorplan_revA.svg"))) == stored_before - 1

    audit = client.get("/api/corrections", params={"document_id": doc["id"]}).json()
    assert len(audit) == 1 and (audit[0]["user"], audit[0]["new_value"], audit[0]["document_id"]) == \
        ("carol", "5.0", doc["id"])


# ---------------------------------------------------------------------------------------------- frontend fallback
def test_unknown_api_path_is_json_404(client, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<!doctype html><title>app</title>", encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setattr(main, "FRONTEND_DIST", tmp_path)

    for path in ("/api/does-not-exist", "/api/documents/1/nope", "/api"):
        r = client.get(path)
        assert r.status_code == 404 and r.headers["content-type"].startswith("application/json"), path
        assert r.json() == {"detail": "Not Found"}
    r = client.get("/some/app/route")
    assert r.status_code == 200 and "<title>app</title>" in r.text
    assert client.get("/assets/app.js").text == "console.log(1)"
    assert "<title>app</title>" in client.get("/../../secret").text        # no escaping the dist folder


def test_no_frontend_build_gives_json_404(client, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "FRONTEND_DIST", tmp_path / "missing")
    r = client.get("/")
    assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
