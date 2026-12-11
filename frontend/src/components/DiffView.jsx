/**
 * DiffView: what changed from Rev A to Rev B.
 *
 * Drawings:
 * - View modes: Rev A, Rev B, or Overlay (Rev B drawn over a faint Rev A; the slider fades Rev A in and out).
 * - Coloured boxes for every changed region: added green, removed red, moved blue, modified amber.
 *   A moved region shows its old place on Rev A and its new place on Rev B (both in Overlay, old one dashed).
 * - The plain-English summary, then tables for title-block, BOM, callout and text changes and the regions.
 *   Click any row: the view switches to the revision and sheet where the change can be seen and zooms to it
 *   (removed things are shown on Rev A, added things on Rev B).
 * - "uncertain" marks changes read from OCR or from fields that were flagged for review.
 * Meshes: Rev B solid inside a ghost outline of Rev A, 3D boxes for added (green) / removed (red) surface, and a
 * table of size / volume / area changes.
 * While the comparison job runs the page refreshes every 2 seconds.
 */
import React, { useCallback, useEffect, useState, lazy, Suspense } from "react";

import { api, BUSY } from "../api.js";
import DrawingCanvas from "./DrawingCanvas.jsx";
// three.js is big: load the 3D viewer only when a mesh is actually shown.
const MeshViewer = lazy(() => import("./MeshViewer.jsx"));

const LEGEND = [
  ["added", "Added"],
  ["removed", "Removed"],
  ["moved", "Moved"],
  ["modified", "Modified"],
];

const show = (v) => (v === null || v === undefined || v === "" ? "∅" : String(v));

function Uncertain({ on }) {
  return on ? (
    <span className="badge badge-warn" title="Read by OCR or flagged for review: check it">
      uncertain
    </span>
  ) : null;
}

export default function DiffView({ diffId }) {
  const [diff, setDiff] = useState(null);
  const [docs, setDocs] = useState({});
  const [error, setError] = useState(null);
  const [mode, setMode] = useState("overlay");
  const [sheet, setSheet] = useState(0);
  const [selected, setSelected] = useState(null);
  const [focus, setFocus] = useState(null);
  const [showGhost, setShowGhost] = useState(true);
  const [showBoxes, setShowBoxes] = useState(true);

  const load = useCallback(async () => {
    try {
      const d = await api.getDiff(diffId);
      setDiff(d);
      setError(null);
      const [a, b] = await Promise.all([api.getDocument(d.doc_a_id), api.getDocument(d.doc_b_id)]);
      setDocs({ a, b });
    } catch (err) {
      setError(err.message);
    }
  }, [diffId]);

  useEffect(() => {
    load();
  }, [load]);

  const busy = diff && (BUSY.has(diff.status) || (diff.job && BUSY.has(diff.job.status)));
  useEffect(() => {
    if (!busy) return undefined;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [busy, load]);

  if (error && !diff) return <div className="page error">{error}</div>;
  if (!diff || !docs.a) return <div className="page muted">Loading…</div>;

  const res = diff.result;
  const title = (
    <div className="doc-header">
      <div>
        <a href="#/" className="muted small">
          ← Library
        </a>
        <h2>
          Compare <a href={`#/doc/${docs.a.id}`}>{docs.a.filename}</a> <span className="rev">Rev {docs.a.revision_label || "A"}</span> →{" "}
          <a href={`#/doc/${docs.b.id}`}>{docs.b.filename}</a> <span className="rev">Rev {docs.b.revision_label || "B"}</span>
        </h2>
      </div>
      <div className="doc-status">
        <span className={`badge ${diff.status === "done" ? "badge-good" : diff.status === "failed" ? "badge-bad" : "badge-busy"}`}>
          {diff.status}
          {busy && diff.job && diff.job.current_step ? ` · ${diff.job.current_step}` : ""}
        </span>
      </div>
    </div>
  );
  if (!res) {
    return (
      <div className="page">
        {title}
        {diff.status === "failed" ? (
          <div className="error">The comparison failed: {diff.job && diff.job.error}</div>
        ) : (
          <div className="muted">Comparing… {diff.job && diff.job.current_step}</div>
        )}
      </div>
    );
  }

  const summary = (
    <section className="card">
      <h3>Summary</h3>
      <ul className="summary">
        {res.summary.map((line, i) => (
          <li key={i}>{line}</li>
        ))}
      </ul>
    </section>
  );

  // ------------------------------------------------------------------ meshes
  if (res.kind === "mesh") {
    const m = res.mesh;
    const boxes = [
      ...(m.added_regions_3d || []).map((g) => ({ ...g, kind: "added" })),
      ...(m.removed_regions_3d || []).map((g) => ({ ...g, kind: "removed" })),
    ];
    const axes = ["X", "Y", "Z"];
    return (
      <div className="page">
        {title}
        <div className="mesh-layout">
          <div>
            <div className="canvas-bar">
              <div className="legend">
                <span className="swatch sw-added" /> material added
                <span className="swatch sw-removed" /> surface only in Rev A
                <span className="swatch sw-ghost" /> Rev A outline
              </div>
              <div className="layers">
                <label className="layer">
                  <input type="checkbox" checked={showGhost} onChange={() => setShowGhost(!showGhost)} /> Rev A ghost
                </label>
                <label className="layer">
                  <input type="checkbox" checked={showBoxes} onChange={() => setShowBoxes(!showBoxes)} /> Change boxes
                </label>
              </div>
            </div>
            <Suspense fallback={<div className="mesh-status">Loading 3D viewer…</div>}>
              <MeshViewer
              models={[
                { url: api.fileUrl(docs.b.id), filename: docs.b.filename, style: "solid" },
                { url: api.fileUrl(docs.a.id), filename: docs.a.filename, style: "ghost" },
              ]}
              boxes={boxes}
              showGhost={showGhost}
              showBoxes={showBoxes}
            />
            </Suspense>
          </div>
          <div>
            {summary}
            <section className="card">
              <h3>Properties</h3>
              <table className="table compact">
                <thead>
                  <tr><th /><th>Rev A</th><th>Rev B</th><th>Change</th></tr>
                </thead>
                <tbody>
                  {axes.map((ax, i) => (
                    <tr key={ax} className={m.extents_delta[i] ? "row-changed" : ""}>
                      <th>Size {ax}</th>
                      <td>{+m.extents_a[i].toFixed(3)}</td>
                      <td>{+m.extents_b[i].toFixed(3)}</td>
                      <td>{m.extents_delta[i] ? `${m.extents_delta[i] > 0 ? "+" : ""}${+m.extents_delta[i].toFixed(3)}` : "—"}</td>
                    </tr>
                  ))}
                  <tr className={m.volume_delta ? "row-changed" : ""}>
                    <th>Volume</th>
                    <td>{m.volume_a.toLocaleString()}</td>
                    <td>{m.volume_b.toLocaleString()}</td>
                    <td>{m.volume_delta ? `${m.volume_delta > 0 ? "+" : ""}${m.volume_delta.toLocaleString()}` : "—"}</td>
                  </tr>
                  <tr>
                    <th>Surface area</th>
                    <td colSpan={2} />
                    <td>{m.area_delta ? `${m.area_delta > 0 ? "+" : ""}${m.area_delta.toLocaleString()}` : "—"}</td>
                  </tr>
                  <tr>
                    <th>Watertight</th>
                    <td>{m.watertight_a ? "yes" : "no"}</td>
                    <td>{m.watertight_b ? "yes" : "no"}</td>
                    <td />
                  </tr>
                </tbody>
              </table>
              <p className="muted small">Surface points farther than {m.tolerance} from the other revision count as changed.</p>
            </section>
          </div>
        </div>
      </div>
    );
  }

  // ------------------------------------------------------------------ drawings
  const docForMode = mode === "A" ? docs.a : docs.b;
  const sheets = docForMode.sheets || [];
  const sheetInfo = sheets.find((s) => s.index === sheet) || sheets[0];
  const underlaySheet = (docs.a.sheets || []).find((s) => s.index === (sheetInfo && sheetInfo.index));
  const sheetCount = Math.max((docs.a.sheets || []).length, (docs.b.sheets || []).length);

  const regions = (res.regions || []).map((r, i) => ({ ...r, _id: `region-${i}` }));
  const overlays = [];
  regions
    .filter((r) => sheetInfo && r.sheet_index === sheetInfo.index)
    .forEach((r) => {
      if (r.kind === "moved" && r.bbox_a && r.bbox_b) {
        if (mode !== "B") overlays.push({ id: `${r._id}`, bbox: r.bbox_a, kind: "moved", dashed: mode === "overlay", label: "moved: old place" });
        if (mode !== "A") overlays.push({ id: mode === "overlay" ? `${r._id}-new` : r._id, bbox: r.bbox_b, kind: "moved", label: "moved: new place" });
      } else {
        overlays.push({ id: r._id, bbox: r.bbox, kind: r.kind, label: r.kind });
      }
    });
  if (focus && focus.bbox && focus.sheet === (sheetInfo && sheetInfo.index)) {
    overlays.push({ id: "focus", bbox: focus.bbox, kind: "focus" });
  }

  // Show a change: pick the revision where it is visible, its sheet, and zoom to it.
  const goTo = (key, { bboxA, bboxB, sheetIndex, prefer }) => {
    let m = mode;
    if (prefer === "A" || (!bboxB && bboxA)) m = "A";
    else if (prefer === "B" || (!bboxA && bboxB)) m = mode === "A" ? "B" : mode;
    const bbox = m === "A" ? bboxA || bboxB : bboxB || bboxA;
    setMode(m);
    if (sheetIndex !== undefined && sheetIndex !== null) setSheet(sheetIndex);
    setSelected(key);
    if (bbox) setFocus({ bbox, key: `${key}-${Date.now()}`, sheet: sheetIndex ?? (sheetInfo && sheetInfo.index) });
  };
  const rowCls = (key) => (selected === key ? "row-selected clickable" : "clickable");

  const tbChanges = res.title_block || [];
  const bom = res.bom || { changed: [], added: [], removed: [] };
  const co = res.callouts || { modified: [], moved: [], added: [], removed: [] };
  const tx = res.text || { modified: [], moved: [], added: [], removed: [] };
  const anyText = ["modified", "moved", "added", "removed"].some((k) => (tx[k] || []).length);

  const textTable = (data, label, keyPrefix) => (
    <table className="table compact">
      <thead>
        <tr><th>Change</th><th>{label}</th><th /></tr>
      </thead>
      <tbody>
        {(data.modified || []).map((c, i) => (
          <tr key={`m${i}`} className={rowCls(`${keyPrefix}m${i}`)} onClick={() => goTo(`${keyPrefix}m${i}`, { bboxA: c.bbox_a, bboxB: c.bbox_b, sheetIndex: c.sheet_index })}>
            <td><span className="kind k-modified">modified</span></td>
            <td><span className="old">{c.old}</span> → <span className="new">{c.new}</span></td>
            <td className="badges">{c.critical && <span className="badge badge-bad">critical</span>}<Uncertain on={c.uncertain} /></td>
          </tr>
        ))}
        {(data.moved || []).map((c, i) => (
          <tr key={`v${i}`} className={rowCls(`${keyPrefix}v${i}`)} onClick={() => goTo(`${keyPrefix}v${i}`, { bboxA: c.bbox_a, bboxB: c.bbox_b, sheetIndex: c.sheet_index })}>
            <td><span className="kind k-moved">moved</span></td>
            <td>{c.old}</td>
            <td className="badges">{c.critical && <span className="badge badge-bad">critical</span>}<Uncertain on={c.uncertain} /></td>
          </tr>
        ))}
        {(data.added || []).map((c, i) => (
          <tr key={`a${i}`} className={rowCls(`${keyPrefix}a${i}`)} onClick={() => goTo(`${keyPrefix}a${i}`, { bboxB: c.bbox, sheetIndex: c.sheet_index, prefer: "B" })}>
            <td><span className="kind k-added">added</span></td>
            <td>{c.text}</td>
            <td className="badges">{c.critical && <span className="badge badge-bad">critical</span>}<Uncertain on={c.uncertain} /></td>
          </tr>
        ))}
        {(data.removed || []).map((c, i) => (
          <tr key={`r${i}`} className={rowCls(`${keyPrefix}r${i}`)} onClick={() => goTo(`${keyPrefix}r${i}`, { bboxA: c.bbox, sheetIndex: c.sheet_index, prefer: "A" })}>
            <td><span className="kind k-removed">removed</span></td>
            <td>{c.text}</td>
            <td className="badges">{c.critical && <span className="badge badge-bad">critical</span>}<Uncertain on={c.uncertain} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <div className="page doc-page">
      {title}
      {error && <div className="error">{error}</div>}
      <div className="doc-layout">
        <div className="doc-canvas">
          <div className="canvas-bar">
            <div className="tabs">
              {[
                ["A", `Rev ${docs.a.revision_label || "A"}`],
                ["B", `Rev ${docs.b.revision_label || "B"}`],
                ["overlay", "Overlay"],
              ].map(([k, label]) => (
                <button key={k} className={mode === k ? "tab active" : "tab"} onClick={() => setMode(k)}>
                  {label}
                </button>
              ))}
              <span className="sep" />
              {Array.from({ length: sheetCount }, (_, i) => (
                <button key={i} className={sheetInfo && sheetInfo.index === i ? "tab active" : "tab"} onClick={() => setSheet(i)}>
                  Sheet {i + 1}
                </button>
              ))}
            </div>
            <div className="legend">
              {LEGEND.map(([k, label]) => (
                <span key={k} className="legend-item">
                  <span className={`swatch sw-${k}`} />
                  {label}
                </span>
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
              onSelect={(oid) => setSelected(oid ? oid.replace(/-new$/, "") : null)}
              focus={focus}
              underlay={mode === "overlay" && underlaySheet ? underlaySheet.image_url : null}
              underlayLabel={`Rev ${docs.a.revision_label || "A"}`}
            />
          ) : (
            <div className="empty">This sheet only exists in Rev {mode === "A" ? docs.b.revision_label || "B" : docs.a.revision_label || "A"}.</div>
          )}
        </div>

        <aside className="side-panel scroll">
          {summary}
          {(res.sheets && (res.sheets.added.length > 0 || res.sheets.removed.length > 0)) && (
            <div className="notice">
              {res.sheets.added.map((s) => `Sheet ${s + 1} only in Rev B. `)}
              {res.sheets.removed.map((s) => `Sheet ${s + 1} only in Rev A. `)}
            </div>
          )}

          {tbChanges.length > 0 && (
            <section className="card">
              <h3>Title block</h3>
              <table className="table compact">
                <tbody>
                  {tbChanges.map((c, i) => (
                    <tr key={i} className={rowCls(`tb${i}`)} onClick={() => goTo(`tb${i}`, { bboxA: c.bbox_a, bboxB: c.bbox_b, sheetIndex: c.sheet_index })}>
                      <th>{c.field}</th>
                      <td><span className="old">{show(c.old)}</span> → <span className="new">{show(c.new)}</span></td>
                      <td><Uncertain on={c.uncertain} /></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          {(bom.changed.length > 0 || bom.added.length > 0 || bom.removed.length > 0) && (
            <section className="card">
              <h3>BOM</h3>
              <table className="table compact">
                <thead>
                  <tr><th>Item</th><th>Change</th><th>Details</th><th /></tr>
                </thead>
                <tbody>
                  {bom.changed.map((c, i) => (
                    <tr key={`c${i}`} className={rowCls(`bc${i}`)} onClick={() => goTo(`bc${i}`, { bboxA: c.bbox_a, bboxB: c.bbox_b, sheetIndex: c.sheet_index })}>
                      <td>{c.item_no}</td>
                      <td><span className="kind k-modified">{c.field}</span></td>
                      <td><span className="old">{show(c.old)}</span> → <span className="new">{show(c.new)}</span></td>
                      <td><Uncertain on={c.uncertain} /></td>
                    </tr>
                  ))}
                  {bom.added.map((r, i) => (
                    <tr key={`a${i}`} className={rowCls(`ba${i}`)} onClick={() => goTo(`ba${i}`, { bboxB: r.bbox, sheetIndex: r.sheet_index, prefer: "B" })}>
                      <td>{r.item_no}</td>
                      <td><span className="kind k-added">added</span></td>
                      <td>{[r.part_number, r.name, r.qty !== null && r.qty !== undefined ? `× ${r.qty}` : "", r.material].filter(Boolean).join(" · ")}</td>
                      <td />
                    </tr>
                  ))}
                  {bom.removed.map((r, i) => (
                    <tr key={`r${i}`} className={rowCls(`br${i}`)} onClick={() => goTo(`br${i}`, { bboxA: r.bbox, sheetIndex: r.sheet_index, prefer: "A" })}>
                      <td>{r.item_no}</td>
                      <td><span className="kind k-removed">removed</span></td>
                      <td>{[r.part_number, r.name, r.qty !== null && r.qty !== undefined ? `× ${r.qty}` : "", r.material].filter(Boolean).join(" · ")}</td>
                      <td />
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          {["modified", "moved", "added", "removed"].some((k) => (co[k] || []).length) && (
            <section className="card">
              <h3>Callouts</h3>
              {textTable(co, "Callout", "co")}
            </section>
          )}

          {anyText && (
            <section className="card">
              <h3>Other text</h3>
              {textTable(tx, "Text", "tx")}
            </section>
          )}

          <section className="card">
            <h3>Changed regions ({regions.length})</h3>
            {regions.length === 0 ? (
              <div className="muted small">No geometric differences.</div>
            ) : (
              <table className="table compact">
                <thead>
                  <tr><th>#</th><th>Sheet</th><th>Kind</th><th>Contains</th></tr>
                </thead>
                <tbody>
                  {regions.map((r, i) => (
                    <tr
                      key={r._id}
                      className={rowCls(r._id)}
                      onClick={() =>
                        goTo(r._id, {
                          bboxA: r.kind === "moved" ? r.bbox_a : r.kind === "added" ? null : r.bbox,
                          bboxB: r.kind === "moved" ? r.bbox_b : r.kind === "removed" ? null : r.bbox,
                          sheetIndex: r.sheet_index,
                          prefer: r.kind === "removed" ? "A" : r.kind === "added" ? "B" : undefined,
                        })
                      }
                    >
                      <td>{i + 1}</td>
                      <td>{r.sheet_index + 1}</td>
                      <td><span className={`kind k-${r.kind}`}>{r.kind}</span></td>
                      <td className="small">
                        {[...new Set([...(r.texts_removed || []), ...(r.texts_added || [])])].slice(0, 3).join(", ") ||
                          <span className="muted">line-work · {r.method}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}
