/**
 * DocumentView: one document. Drawings show the sheet on a pan-and-zoom canvas with boxes for everything that was
 * extracted; meshes show a 3D viewer and their measured properties.
 *
 * Side panel tabs: Title block · BOM · Callouts · Audit.
 * - Every row shows a confidence badge (green >= 0.9, amber >= 0.7, red below) and its source
 *   (vector / ocr / llm / manual). Rows flagged "needs review" are marked.
 * - Click a row: its box is selected and the canvas zooms to it (switching sheet if needed).
 *   Click a box: its row is selected and scrolled into view.
 * - Click a value to correct it (EditableCell). Each correction is stored in the audit trail with your name and
 *   reason; the row then shows source "manual" at confidence 1.0.
 * - Layer toggles hide/show each kind of box, or show only rows that need review.
 * While the document is being processed the page refreshes every 2 seconds.
 */
import React, { useCallback, useEffect, useMemo, useState, lazy, Suspense } from "react";

import { api, isBusy } from "../api.js";
import DrawingCanvas from "./DrawingCanvas.jsx";
import EditableCell from "./EditableCell.jsx";
// three.js is big: load the 3D viewer only when a mesh is actually shown.
const MeshViewer = lazy(() => import("./MeshViewer.jsx"));

const TITLE_FIELDS = ["title", "part_number", "revision", "material", "scale", "units", "author", "date", "sheet"];
const FIELD_LABEL = {
  title: "Title",
  part_number: "Part number",
  revision: "Revision",
  material: "Material",
  scale: "Scale",
  units: "Units",
  author: "Drawn by",
  date: "Date",
  sheet: "Sheet",
};

export function ConfBadge({ value }) {
  if (value === null || value === undefined) return null;
  const cls = value >= 0.9 ? "badge-good" : value >= 0.7 ? "badge-warn" : "badge-bad";
  return (
    <span className={`badge ${cls}`} title="Confidence">
      {Math.round(value * 100)}%
    </span>
  );
}

export function SourceBadge({ value }) {
  return value ? <span className={`badge src src-${value}`}>{value}</span> : null;
}

const needsReview = (row) => row.needs_review || (row.confidence !== null && row.confidence < 0.7);
const fmt = (v) => (v === null || v === undefined ? "" : String(v));

export default function DocumentView({ docId, query }) {
  const [doc, setDoc] = useState(null);
  const [error, setError] = useState(null);
  const [sheet, setSheet] = useState(0);
  const [tab, setTab] = useState("title_block");
  const [layers, setLayers] = useState({ title_block: true, bom: true, callout: true, reviewOnly: false });
  const [selected, setSelected] = useState(null); // overlay id, e.g. "bom-12"
  const [focus, setFocus] = useState(null);
  const [audit, setAudit] = useState([]);

  const load = useCallback(async () => {
    try {
      const [d, a] = await Promise.all([api.getDocument(docId), api.corrections(docId)]);
      setDoc(d);
      setAudit(a);
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }, [docId]);

  useEffect(() => {
    load();
  }, [load]);

  const busy = doc && isBusy(doc);
  useEffect(() => {
    if (!busy) return undefined;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [busy, load]);

  // Every extracted row with its overlay id and entity type.
  const rows = useMemo(() => {
    if (!doc) return [];
    return [
      ...(doc.title_block || []).map((r) => ({ ...r, _type: "title_block", _oid: `title_block-${r.id}` })),
      ...(doc.bom || []).map((r) => ({ ...r, _type: "bom", _oid: `bom-${r.id}` })),
      ...(doc.callouts || []).map((r) => ({ ...r, _type: "callout", _oid: `callout-${r.id}` })),
    ];
  }, [doc]);

  const select = useCallback(
    (row) => {
      setSelected(row._oid);
      if (row.bbox) {
        if (row.sheet_index !== sheet) setSheet(row.sheet_index);
        setFocus({ bbox: row.bbox, key: `${row._oid}-${Date.now()}` });
      }
    },
    [sheet]
  );

  // #/doc/5?bom=12 (from BOM search) opens with that row selected.
  const wanted = query && query.get("bom");
  useEffect(() => {
    if (!wanted || !doc) return;
    const row = rows.find((r) => r._oid === `bom-${wanted}`);
    if (row) {
      setTab("bom");
      select(row);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted, doc && doc.id]);

  // Clicking a box: select its row and scroll it into view.
  const onCanvasSelect = (oid) => {
    setSelected(oid);
    if (!oid) return;
    const row = rows.find((r) => r._oid === oid);
    if (row) setTab(row._type);
  };
  useEffect(() => {
    if (!selected) return;
    const el = document.getElementById(`row-${selected}`);
    if (el) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [selected, tab]);

  if (error && !doc) return <div className="page error">{error}</div>;
  if (!doc) return <div className="page muted">Loading…</div>;

  const save = (entity, row, field) => async (value, reason) => {
    await api.correct(entity, row.id, { [field]: value }, reason);
    await load();
  };

  const header = (
    <div className="doc-header">
      <div>
        <a href="#/" className="muted small">
          ← Library
        </a>
        <h2>
          {doc.filename} {doc.revision_label && <span className="rev">Rev {doc.revision_label}</span>}
        </h2>
      </div>
      <div className="doc-status">
        <span className={`badge ${doc.status === "done" ? "badge-good" : doc.status === "failed" ? "badge-bad" : "badge-busy"}`}>
          {doc.status}
          {busy && doc.job && doc.job.current_step ? ` · ${doc.job.current_step}` : ""}
        </span>
        {doc.meta && doc.meta.ai && (
          <span className="muted small" title={(doc.meta.ai.notes || []).join("\n")}>
            AI assist: {doc.meta.ai.status}
          </span>
        )}
        <button
          disabled={busy}
          onClick={async () => {
            try {
              await api.reprocess(doc.id);
              load();
            } catch (err) {
              setError(err.message);
            }
          }}
          title="Run extraction again (your corrections are re-applied)"
        >
          Reprocess
        </button>
      </div>
    </div>
  );

  // ------------------------------------------------------------------ meshes
  if (doc.kind === "mesh") {
    const m = (doc.meta || {}).mesh;
    return (
      <div className="page">
        {header}
        {error && <div className="error">{error}</div>}
        {!m ? (
          <div className="muted">{busy ? "Measuring the mesh…" : "No mesh data."}</div>
        ) : (
          <div className="mesh-layout">
            <Suspense fallback={<div className="mesh-status">Loading 3D viewer…</div>}>
              <MeshViewer models={[{ url: api.fileUrl(doc.id), filename: doc.filename, style: "solid" }]} />
            </Suspense>
            <table className="table props">
              <tbody>
                <tr><th>Size (X × Y × Z)</th><td>{m.extents.map((v) => +v.toFixed(3)).join(" × ")}</td></tr>
                <tr><th>Bounds</th><td>{JSON.stringify(m.bounds)}</td></tr>
                <tr><th>Volume</th><td>{m.volume.toLocaleString()}{m.volume_reliable ? "" : " (not reliable: mesh not closed)"}</td></tr>
                <tr><th>Surface area</th><td>{m.area.toLocaleString()}</td></tr>
                <tr><th>Watertight</th><td>{m.watertight ? "yes" : "no"}</td></tr>
                <tr><th>Triangles / vertices</th><td>{m.triangles.toLocaleString()} / {m.vertices.toLocaleString()}</td></tr>
              </tbody>
            </table>
          </div>
        )}
      </div>
    );
  }

  // ------------------------------------------------------------------ drawings
  const sheetInfo = (doc.sheets || []).find((s) => s.index === sheet) || (doc.sheets || [])[0];
  const overlays = rows
    .filter((r) => r.bbox && r.sheet_index === (sheetInfo && sheetInfo.index) && layers[r._type])
    .filter((r) => !layers.reviewOnly || needsReview(r))
    .map((r) => ({
      id: r._oid,
      bbox: r.bbox,
      kind: needsReview(r) ? `${r._type} review` : r._type,
      label: r._type === "title_block" ? `${r.field}: ${fmt(r.value)}` : r._type === "bom" ? `BOM ${r.item_no} ${fmt(r.name)}` : r.text,
    }));

  const rowProps = (r) => ({
    id: `row-${r._oid}`,
    className: [selected === r._oid ? "row-selected" : "", needsReview(r) ? "row-review" : "", r.bbox ? "clickable" : ""]
      .join(" ")
      .trim(),
    onClick: () => select(r),
  });

  const tb = {};
  rows.filter((r) => r._type === "title_block").forEach((r) => (tb[r.field] = r));
  const bomRows = rows.filter((r) => r._type === "bom");
  const callouts = rows.filter((r) => r._type === "callout").filter((r) => !layers.reviewOnly || needsReview(r));

  return (
    <div className="page doc-page">
      {header}
      {error && <div className="error">{error}</div>}
      {doc.job && doc.job.status === "retry_wait" && (
        <div className="notice">
          Waiting to retry ({doc.job.error}). Next attempt: {doc.job.next_run_at && new Date(doc.job.next_run_at).toLocaleTimeString()}
        </div>
      )}
      <div className="doc-layout">
        <div className="doc-canvas">
          <div className="canvas-bar">
            <div className="tabs">
              {(doc.sheets || []).map((s) => (
                <button key={s.index} className={s.index === (sheetInfo && sheetInfo.index) ? "tab active" : "tab"} onClick={() => setSheet(s.index)}>
                  Sheet {s.index + 1}
                  {s.text_source === "ocr" && <span className="badge src src-ocr">ocr</span>}
                </button>
              ))}
            </div>
            <div className="layers">
              {[
                ["title_block", "Title block"],
                ["bom", "BOM"],
                ["callout", "Callouts"],
                ["reviewOnly", "Needs review only"],
              ].map(([k, label]) => (
                <label key={k} className={`layer layer-${k}`}>
                  <input type="checkbox" checked={layers[k]} onChange={() => setLayers((l) => ({ ...l, [k]: !l[k] }))} />
                  {label}
                </label>
              ))}
            </div>
          </div>
          {sheetInfo ? (
            <DrawingCanvas
              src={sheetInfo.image_url}
              width={sheetInfo.image_w}
              height={sheetInfo.image_h}
              overlays={overlays}
              selectedId={selected}
              onSelect={onCanvasSelect}
              focus={focus}
            />
          ) : (
            <div className="empty">{busy ? "Processing… the sheets appear when ingest is done." : "No sheets."}</div>
          )}
        </div>

        <aside className="side-panel">
          <div className="tabs">
            {[
              ["title_block", `Title block`],
              ["bom", `BOM (${bomRows.length})`],
              ["callout", `Callouts (${(doc.callouts || []).length})`],
              ["audit", `Audit (${audit.length})`],
            ].map(([k, label]) => (
              <button key={k} className={tab === k ? "tab active" : "tab"} onClick={() => setTab(k)}>
                {label}
              </button>
            ))}
          </div>

          <div className="panel-body">
            {tab === "title_block" && (
              <table className="table compact">
                <tbody>
                  {TITLE_FIELDS.map((f) => {
                    const r = tb[f];
                    if (!r) {
                      return (
                        <tr key={f}>
                          <th>{FIELD_LABEL[f]}</th>
                          <td>
                            <EditableCell
                              value={null}
                              title="Not found on the drawing: click to add it"
                              onSave={async (value, reason) => {
                                await api.addTitleField(doc.id, f, value, reason);
                                await load();
                              }}
                            />
                          </td>
                          <td className="muted small">not found</td>
                        </tr>
                      );
                    }
                    return (
                      <tr key={f} {...rowProps(r)}>
                        <th>{FIELD_LABEL[f]}</th>
                        <td>
                          <EditableCell value={r.value} onSave={save("title_block", r, "value")} />
                        </td>
                        <td className="badges">
                          <ConfBadge value={r.confidence} />
                          <SourceBadge value={r.source} />
                          {r.needs_review && <span className="badge badge-bad">review</span>}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            )}

            {tab === "bom" &&
              (bomRows.length === 0 ? (
                <div className="empty">No BOM / parts list found on this drawing.</div>
              ) : (
                <table className="table compact">
                  <thead>
                    <tr>
                      <th>Item</th>
                      <th>Part no.</th>
                      <th>Name</th>
                      <th>Qty</th>
                      <th>Material</th>
                      <th />
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {bomRows
                      .filter((r) => !layers.reviewOnly || needsReview(r))
                      .map((r) => (
                        <tr key={r.id} {...rowProps(r)}>
                          <td style={{ paddingLeft: 6 + 14 * (r.level || 0) }} title={r.parent_item_no ? `child of item ${r.parent_item_no}` : ""}>
                            {r.level > 0 && <span className="tree">└</span>}
                            <EditableCell value={r.item_no} onSave={save("bom", r, "item_no")} />
                          </td>
                          <td><EditableCell value={r.part_number} onSave={save("bom", r, "part_number")} /></td>
                          <td><EditableCell value={r.name} onSave={save("bom", r, "name")} /></td>
                          <td className="num"><EditableCell value={r.qty} onSave={save("bom", r, "qty")} /></td>
                          <td><EditableCell value={r.material} onSave={save("bom", r, "material")} /></td>
                          <td className="badges">
                            <ConfBadge value={r.confidence} />
                            <SourceBadge value={r.source} />
                          </td>
                          <td>
                            <button
                              className="icon danger"
                              title="Delete this row (recorded in the audit trail)"
                              onClick={async (e) => {
                                e.stopPropagation();
                                const reason = window.prompt(`Delete BOM item ${r.item_no}? Reason (for the audit trail):`, "");
                                if (reason === null) return;
                                try {
                                  await api.deleteBomRow(r.id, reason);
                                  await load();
                                } catch (err) {
                                  setError(err.message);
                                }
                              }}
                            >
                              ✕
                            </button>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              ))}

            {tab === "callout" &&
              (callouts.length === 0 ? (
                <div className="empty">No callouts found{layers.reviewOnly ? " that need review" : ""}.</div>
              ) : (
                <table className="table compact">
                  <thead>
                    <tr>
                      <th>Kind</th>
                      <th>Text</th>
                      <th>Nominal</th>
                      <th>Tol + / −</th>
                      <th>Critical</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {callouts.map((r) => (
                      <tr key={r.id} {...rowProps(r)}>
                        <td><span className="kind">{r.kind}</span></td>
                        <td><EditableCell value={r.text} onSave={save("callout", r, "text")} /></td>
                        <td className="num"><EditableCell value={r.nominal} onSave={save("callout", r, "nominal")} /></td>
                        <td className="num nowrap">
                          <EditableCell value={r.tol_plus} onSave={save("callout", r, "tol_plus")} /> /{" "}
                          <EditableCell value={r.tol_minus} onSave={save("callout", r, "tol_minus")} />
                        </td>
                        <td>
                          <EditableCell
                            value={r.critical ? "yes" : "no"}
                            title="Type yes or no"
                            onSave={(v, reason) => save("callout", r, "critical")(/^(y|yes|true|1)$/i.test(v.trim()) ? "true" : "false", reason)}
                          />
                        </td>
                        <td className="badges">
                          <ConfBadge value={r.confidence} />
                          <SourceBadge value={r.source} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ))}

            {tab === "audit" &&
              (audit.length === 0 ? (
                <div className="empty">No corrections yet. Click any value to correct it.</div>
              ) : (
                <table className="table compact">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Who</th>
                      <th>What</th>
                      <th>Change</th>
                      <th>Was</th>
                      <th>Reason</th>
                    </tr>
                  </thead>
                  <tbody>
                    {audit.map((c) => (
                      <tr key={c.id}>
                        <td className="nowrap small">{new Date(c.created_at).toLocaleString()}</td>
                        <td>{c.user}</td>
                        <td className="small">
                          {c.entity_type} <strong>{c.entity_key}</strong> · {c.field === "__deleted__" ? "deleted" : c.field}
                        </td>
                        <td className="small">
                          {c.field === "__deleted__" ? (
                            <span className="muted">row removed</span>
                          ) : (
                            <>
                              <span className="old">{fmt(c.old_value) || "∅"}</span> → <span className="new">{fmt(c.new_value) || "∅"}</span>
                            </>
                          )}
                        </td>
                        <td><SourceBadge value={c.previous_source} /></td>
                        <td className="small">{c.reason || <span className="muted">—</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ))}
          </div>
        </aside>
      </div>
    </div>
  );
}
