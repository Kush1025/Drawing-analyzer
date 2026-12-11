/**
 * Library: upload drawings and see everything that has been uploaded.
 *
 * - Drop files on the upload zone (or click it to pick files). Each file is uploaded on its own; the server
 *   answers at once (202) and processes it in the background.
 * - Documents are grouped by part (the server guesses the group from names like "bracket_revA.pdf").
 * - While any document is still being processed, the list refreshes every 2 seconds so statuses update live.
 * - Tick exactly two documents and press Compare to start a revision diff (the older revision becomes Rev A).
 *   If those two were already compared, the finished comparison opens instead of computing it again.
 * - "Comparisons" lists every revision diff made so far (on the public demo: the pre-built sample diffs).
 */
import React, { useCallback, useEffect, useRef, useState } from "react";

import { api, isBusy } from "../api.js";

const KIND_LABEL = { pdf: "PDF", svg: "SVG", image: "Scan / image", mesh: "3D mesh" };

function StatusBadge({ doc }) {
  const job = doc.job || {};
  let text = doc.status;
  let cls = "badge";
  if (job.status === "retry_wait") {
    text = job.attempts ? `retrying (error ${job.attempts})` : "waiting (rate limit)";
    cls += " badge-warn";
  } else if (doc.status === "done") cls += " badge-good";
  else if (doc.status === "failed") cls += " badge-bad";
  else cls += " badge-busy";
  const step = isBusy(doc) && job.current_step ? ` · ${job.current_step}` : "";
  return (
    <span className={cls} title={job.error || ""}>
      {text}
      {step}
    </span>
  );
}

export default function Library() {
  const [docs, setDocs] = useState(null);
  const [diffs, setDiffs] = useState([]);
  const [error, setError] = useState(null);
  const [uploads, setUploads] = useState([]); // [{name, state, message}]
  const [selected, setSelected] = useState([]); // document ids, in the order they were ticked
  const [dragOver, setDragOver] = useState(false);
  const [comparing, setComparing] = useState(false);
  const fileInput = useRef(null);

  const load = useCallback(async () => {
    try {
      const [list, diffList] = await Promise.all([api.listDocuments(), api.listDiffs()]);
      setDocs(list);
      setDiffs(diffList);
      setError(null);
      setSelected((sel) => sel.filter((id) => list.some((d) => d.id === id)));
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Poll while anything is still being processed.
  const busy = (docs || []).some(isBusy);
  useEffect(() => {
    if (!busy) return undefined;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [busy, load]);

  const uploadFiles = async (files) => {
    const list = Array.from(files);
    setUploads(list.map((f) => ({ name: f.name, state: "uploading" })));
    await Promise.all(
      list.map(async (f, i) => {
        try {
          await api.upload(f);
          setUploads((u) => u.map((x, j) => (j === i ? { ...x, state: "queued" } : x)));
        } catch (err) {
          setUploads((u) => u.map((x, j) => (j === i ? { ...x, state: "failed", message: err.message } : x)));
        }
      })
    );
    load();
  };

  const toggle = (id) =>
    setSelected((sel) => (sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id].slice(-2)));

  const compare = async () => {
    const [a, b] = selected
      .map((id) => docs.find((d) => d.id === id))
      .sort((x, y) => (x.revision_label || "").localeCompare(y.revision_label || "") || x.id - y.id);
    setComparing(true);
    setError(null);
    try {
      const done = diffs.find((d) => d.doc_a_id === a.id && d.doc_b_id === b.id && d.status === "done");
      const diff = done || (await api.createDiff(a.id, b.id));
      window.location.hash = `#/diff/${diff.id}`;
    } catch (err) {
      setError(err.message);
    } finally {
      setComparing(false);
    }
  };

  const reprocess = async (doc) => {
    try {
      await api.reprocess(doc.id);
      load();
    } catch (err) {
      setError(err.message);
    }
  };

  const remove = async (doc) => {
    const ok = window.confirm(
      `Delete "${doc.filename}"?\n\nIts extracted data and any revision diffs that use it are deleted too.\n` +
        "The audit trail of corrections is kept."
    );
    if (!ok) return;
    try {
      await api.deleteDocument(doc.id);
      load();
    } catch (err) {
      setError(err.message);
    }
  };

  const groups = {};
  (docs || []).forEach((d) => {
    const g = d.part_group || "(ungrouped)";
    (groups[g] = groups[g] || []).push(d);
  });
  const groupNames = Object.keys(groups).sort();

  return (
    <div className="page library">
      <div
        className={dragOver ? "dropzone over" : "dropzone"}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          if (e.dataTransfer.files.length) uploadFiles(e.dataTransfer.files);
        }}
        onClick={() => fileInput.current && fileInput.current.click()}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && fileInput.current.click()}
      >
        <strong>Drop drawings here</strong> or click to choose files
        <div className="muted small">PDF (multi-sheet), SVG, PNG / JPG / TIFF scans, STL / OBJ / PLY meshes</div>
        <input
          ref={fileInput}
          type="file"
          multiple
          hidden
          accept=".pdf,.svg,.png,.jpg,.jpeg,.tif,.tiff,.stl,.obj,.ply"
          onChange={(e) => {
            if (e.target.files.length) uploadFiles(e.target.files);
            e.target.value = "";
          }}
        />
      </div>

      {uploads.length > 0 && (
        <ul className="upload-list">
          {uploads.map((u, i) => (
            <li key={i} className={u.state === "failed" ? "error" : ""}>
              {u.name}: {u.state}
              {u.message ? ` (${u.message})` : ""}
            </li>
          ))}
        </ul>
      )}

      <div className="toolbar">
        <h2>Documents</h2>
        <span className="muted small">Tick two revisions to compare them.</span>
        <button className="primary" disabled={selected.length !== 2 || comparing} onClick={compare}>
          {comparing ? "Starting…" : `Compare${selected.length ? ` (${selected.length}/2)` : ""}`}
        </button>
      </div>
      {error && <div className="error">{error}</div>}
      {docs === null && <div className="muted">Loading…</div>}
      {docs && docs.length === 0 && <div className="empty">No documents yet: drop some drawings above.</div>}

      {groupNames.map((g) => (
        <section key={g} className="group">
          <h3>{g}</h3>
          <table className="table">
            <thead>
              <tr>
                <th className="col-check" />
                <th>File</th>
                <th>Rev</th>
                <th>Type</th>
                <th>Sheets</th>
                <th>Status</th>
                <th>Uploaded</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {groups[g]
                .slice()
                .sort((a, b) => (a.revision_label || "").localeCompare(b.revision_label || "") || a.id - b.id)
                .map((d) => (
                  <tr key={d.id} className={selected.includes(d.id) ? "row-selected" : ""}>
                    <td className="col-check">
                      <input
                        type="checkbox"
                        aria-label={`select ${d.filename}`}
                        checked={selected.includes(d.id)}
                        onChange={() => toggle(d.id)}
                      />
                    </td>
                    <td>
                      <a href={`#/doc/${d.id}`}>{d.filename}</a>
                      {d.seeded && (
                        <span className="badge" title="One of the demo's sample drawings (can't be deleted)">
                          sample
                        </span>
                      )}
                    </td>
                    <td>{d.revision_label || <span className="muted">—</span>}</td>
                    <td>{KIND_LABEL[d.kind] || d.kind}</td>
                    <td>{d.kind === "mesh" ? "—" : d.page_count || "—"}</td>
                    <td>
                      <StatusBadge doc={d} />
                    </td>
                    <td className="muted small">{d.created_at ? new Date(d.created_at).toLocaleString() : ""}</td>
                    <td className="actions">
                      <button onClick={() => reprocess(d)} disabled={isBusy(d)} title="Run extraction again">
                        Reprocess
                      </button>
                      {!d.seeded && (
                        <button className="danger" onClick={() => remove(d)} disabled={d.job && d.job.status === "running"}>
                          Delete
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </section>
      ))}

      {docs && diffs.length > 0 && (
        <section className="group">
          <h3>Comparisons</h3>
          <table className="table">
            <thead>
              <tr>
                <th>Rev A → Rev B</th>
                <th>Status</th>
                <th>Summary</th>
              </tr>
            </thead>
            <tbody>
              {diffs.map((df) => {
                const name = (id) => (docs.find((d) => d.id === id) || {}).filename || `#${id}`;
                return (
                  <tr key={df.id} className="clickable" onClick={() => (window.location.hash = `#/diff/${df.id}`)}>
                    <td>
                      <a href={`#/diff/${df.id}`}>
                        {name(df.doc_a_id)} → {name(df.doc_b_id)}
                      </a>
                    </td>
                    <td>
                      <span className={`badge ${df.status === "done" ? "badge-good" : df.status === "failed" ? "badge-bad" : "badge-busy"}`}>
                        {df.status}
                      </span>
                    </td>
                    <td className="muted small">
                      {(df.summary || []).slice(0, 1).join("")}
                      {(df.summary || []).length > 1 ? ` (+${df.summary.length - 1} more)` : ""}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
