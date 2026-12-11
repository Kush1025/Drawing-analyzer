/**
 * Talking to the backend.
 *
 * One small `request` helper does every call: it sends JSON, parses the JSON answer, and turns an error response
 * into a thrown Error whose message is the API's own `detail` text (so the UI can show it as-is).
 * In development Vite forwards /api to the FastAPI server (vite.config.js); in production FastAPI serves this app.
 *
 * The engineer's name (typed in the header, kept in localStorage) is sent with every correction for the audit trail.
 */

const USER_KEY = "drawing-analyzer.user";

export function getUser() {
  return localStorage.getItem(USER_KEY) || "";
}

export function setUser(name) {
  localStorage.setItem(USER_KEY, name.trim());
}

function who() {
  return getUser() || "anonymous";
}

async function request(method, url, body) {
  const options = { method, headers: {} };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const res = await fetch(url, options);
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = text;
  }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : `${res.status} ${res.statusText}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

const qs = (params) => {
  const p = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") p.set(k, v);
  });
  const s = p.toString();
  return s ? `?${s}` : "";
};

export const api = {
  health: () => request("GET", "/api/health"),

  // documents
  listDocuments: () => request("GET", "/api/documents"),
  getDocument: (id) => request("GET", `/api/documents/${id}`),
  upload: (file) => {
    const form = new FormData();
    form.append("file", file);
    return request("POST", "/api/documents", form);
  },
  reprocess: (id) => request("POST", `/api/documents/${id}/reprocess`),
  deleteDocument: (id) => request("DELETE", `/api/documents/${id}`),
  fileUrl: (id) => `/api/documents/${id}/file`,

  // corrections (audit trail)
  correct: (entity, rowId, changes, reason) =>
    request("PATCH", `/api/${entity}/${rowId}`, { changes, user: who(), reason: reason || null }),
  addTitleField: (docId, field, value, reason) =>
    request("POST", `/api/documents/${docId}/title_block`, { field, value, user: who(), reason: reason || null }),
  deleteBomRow: (rowId, reason) => request("DELETE", `/api/bom/${rowId}${qs({ user: who(), reason })}`),
  corrections: (docId) => request("GET", `/api/corrections${qs({ document_id: docId })}`),

  // queries
  searchBom: (params) => request("GET", `/api/bom${qs(params)}`),

  // diffs
  createDiff: (docAId, docBId) => request("POST", "/api/diffs", { doc_a_id: docAId, doc_b_id: docBId }),
  listDiffs: () => request("GET", "/api/diffs"),
  getDiff: (id) => request("GET", `/api/diffs/${id}`),
};

/** Statuses meaning "work still in progress": keep polling while any of these is showing. */
export const BUSY = new Set(["queued", "processing", "running", "retry_wait"]);

export function isBusy(doc) {
  return BUSY.has(doc.status) || (doc.job && BUSY.has(doc.job.status));
}
