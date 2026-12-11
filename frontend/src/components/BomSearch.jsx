/**
 * BomSearch: query BOM rows across every document.
 *
 * Fields map straight to GET /api/bom: free text (item, part number, name or material), material, part number
 * (all case-insensitive "contains") and a minimum quantity. Each result links to its document with that row
 * selected (#/doc/:id?bom=<rowId>), which zooms the drawing to the row.
 */
import React, { useEffect, useState } from "react";

import { api } from "../api.js";
import { ConfBadge, SourceBadge } from "./DocumentView.jsx";

const EMPTY = { q: "", material: "", part_number: "", min_qty: "" };

export default function BomSearch() {
  const [form, setForm] = useState(EMPTY);
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);

  const search = async (params) => {
    setLoading(true);
    setError(null);
    try {
      setRows(await api.searchBom(params));
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    search(EMPTY);
  }, []);

  const field = (key, label, props = {}) => (
    <label className="field">
      <span>{label}</span>
      <input value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} {...props} />
    </label>
  );

  return (
    <div className="page">
      <h2>BOM search</h2>
      <form
        className="search-form"
        onSubmit={(e) => {
          e.preventDefault();
          search(form);
        }}
      >
        {field("q", "Anything", { placeholder: "e.g. washer, 2.1, HP-210", autoFocus: true })}
        {field("material", "Material", { placeholder: "e.g. steel" })}
        {field("part_number", "Part number", { placeholder: "e.g. SC-M6" })}
        {field("min_qty", "Min qty", { type: "number", min: 0, step: "any", className: "narrow" })}
        <button className="primary" type="submit" disabled={loading}>
          {loading ? "Searching…" : "Search"}
        </button>
        <button
          type="button"
          onClick={() => {
            setForm(EMPTY);
            search(EMPTY);
          }}
        >
          Clear
        </button>
      </form>
      {error && <div className="error">{error}</div>}
      {rows && (
        <>
          <div className="muted small">
            {rows.length} row{rows.length === 1 ? "" : "s"}
            {rows.length === 500 ? " (first 500)" : ""}
          </div>
          <table className="table">
            <thead>
              <tr>
                <th>Document</th>
                <th>Rev</th>
                <th>Item</th>
                <th>Part no.</th>
                <th>Name</th>
                <th className="num">Qty</th>
                <th>Material</th>
                <th>Parent</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="clickable" onClick={() => (window.location.hash = `#/doc/${r.document_id}?bom=${r.id}`)}>
                  <td>
                    <a href={`#/doc/${r.document_id}?bom=${r.id}`}>{r.filename}</a>
                  </td>
                  <td>{r.revision_label || "—"}</td>
                  <td style={{ paddingLeft: 8 + 14 * (r.level || 0) }}>{r.item_no}</td>
                  <td>{r.part_number || <span className="muted">—</span>}</td>
                  <td>{r.name}</td>
                  <td className="num">{r.qty ?? <span className="muted">—</span>}</td>
                  <td>{r.material}</td>
                  <td>{r.parent_item_no || ""}</td>
                  <td className="badges">
                    <ConfBadge value={r.confidence} />
                    <SourceBadge value={r.source} />
                    {r.needs_review && <span className="badge badge-bad">review</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
