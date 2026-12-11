/**
 * EditableCell: shows a value; click it to correct it.
 *
 * Editing shows the new value plus a short "reason" box (optional, but it goes into the audit trail).
 * Enter or Save sends it through `onSave(newValue, reason)`, which should return a promise; while it runs the
 * inputs are disabled, and if it fails the API's message is shown under the inputs. Escape or Cancel gives up.
 * A value of null/empty shows as an em dash so an empty field is still clickable.
 */
import React, { useEffect, useRef, useState } from "react";

export default function EditableCell({ value, onSave, display, title = "Click to correct", placeholder = "" }) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const inputRef = useRef(null);

  useEffect(() => {
    if (editing && inputRef.current) inputRef.current.select();
  }, [editing]);

  const start = (e) => {
    e.stopPropagation();
    setDraft(value === null || value === undefined ? "" : String(value));
    setReason("");
    setError(null);
    setEditing(true);
  };
  const cancel = () => {
    setEditing(false);
    setError(null);
  };
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await onSave(draft, reason);
      setEditing(false);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  const onKey = (e) => {
    if (e.key === "Enter") save();
    if (e.key === "Escape") cancel();
  };

  if (!editing) {
    const shown = display !== undefined ? display : value;
    return (
      <button type="button" className="cell-value" title={title} onClick={start}>
        {shown === null || shown === undefined || shown === "" ? <span className="muted">—</span> : String(shown)}
      </button>
    );
  }
  return (
    <div className="cell-edit" onClick={(e) => e.stopPropagation()}>
      <input
        ref={inputRef}
        value={draft}
        placeholder={placeholder}
        disabled={busy}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={onKey}
      />
      <input
        className="reason"
        value={reason}
        placeholder="Reason (for the audit trail)"
        disabled={busy}
        onChange={(e) => setReason(e.target.value)}
        onKeyDown={onKey}
      />
      <div className="cell-actions">
        <button type="button" className="primary" disabled={busy} onClick={save}>
          {busy ? "Saving…" : "Save"}
        </button>
        <button type="button" disabled={busy} onClick={cancel}>
          Cancel
        </button>
      </div>
      {error && <div className="error small">{error}</div>}
    </div>
  );
}
