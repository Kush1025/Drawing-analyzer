/**
 * DrawingCanvas: a pan-and-zoom view of one sheet image with clickable overlay boxes.
 *
 * How it works: the image and an <svg> of boxes sit together in one "stage" div that is moved and scaled with a
 * single CSS transform (translate + scale). The svg's viewBox is the image's own pixel size, and each box is a
 * normalised bbox (0..1, top-left origin) times that size, so boxes stay locked to the drawing at any zoom.
 *
 * - Wheel: zoom around the mouse pointer. The listener is added natively with {passive: false}; React's onWheel is
 *   passive, and then the page would scroll instead.
 * - Drag: pan. A press + release that moved less than 3 px counts as a click; only then is a box under the
 *   pointer selected (so a drag that starts on a box never selects it).
 * - `focus` ({bbox, key}): animate so that box fills about 40% of the view. Change `key` to re-focus the same box.
 * - `underlay` (an image URL): drawn underneath for onion-skin comparing; the main image is multiplied on top,
 *   so lines of both show. The slider sets the underlay's opacity.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";

const CLICK_PX = 3;
const MIN_SCALE = 0.02;
const MAX_SCALE = 12;

export default function DrawingCanvas({
  src,
  width,
  height,
  overlays = [],
  selectedId = null,
  onSelect,
  focus = null,
  underlay = null,
  underlayLabel = "Underlay",
}) {
  const boxRef = useRef(null);
  const [view, setView] = useState({ s: 0.2, x: 0, y: 0 });
  const viewRef = useRef(view);
  const [animate, setAnimate] = useState(false);
  const [underOpacity, setUnderOpacity] = useState(0.6);
  const drag = useRef(null);
  const fitted = useRef(false);

  const apply = useCallback((v, smooth = false) => {
    const s = Math.min(MAX_SCALE, Math.max(MIN_SCALE, v.s));
    const next = { s, x: v.x, y: v.y };
    viewRef.current = next;
    setAnimate(smooth);
    setView(next);
  }, []);

  const fit = useCallback(
    (smooth = false) => {
      const el = boxRef.current;
      if (!el || !width || !height) return;
      const { width: cw, height: ch } = el.getBoundingClientRect();
      if (!cw || !ch) return;
      const s = Math.min(cw / width, ch / height) * 0.96;
      apply({ s, x: (cw - width * s) / 2, y: (ch - height * s) / 2 }, smooth);
    },
    [width, height, apply]
  );

  // Fit when the sheet changes, and the first time the container gets a size.
  useEffect(() => {
    fitted.current = false;
    const el = boxRef.current;
    if (!el) return undefined;
    const ro = new ResizeObserver(() => {
      if (!fitted.current && el.clientWidth > 0) {
        fitted.current = true;
        fit();
      }
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [src, width, height, fit]);

  const zoomAt = useCallback(
    (mx, my, factor, smooth = false) => {
      const v = viewRef.current;
      const s = Math.min(MAX_SCALE, Math.max(MIN_SCALE, v.s * factor));
      const k = s / v.s;
      apply({ s, x: mx - (mx - v.x) * k, y: my - (my - v.y) * k }, smooth);
    },
    [apply]
  );

  // Wheel zoom around the cursor (native, non-passive listener).
  useEffect(() => {
    const el = boxRef.current;
    if (!el) return undefined;
    const onWheel = (e) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoomAt(e.clientX - r.left, e.clientY - r.top, Math.exp(-e.deltaY * 0.0015));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt]);

  // Focus on a box: it fills ~40% of the view, centred.
  useEffect(() => {
    if (!focus || !focus.bbox || !width || !height) return;
    const el = boxRef.current;
    if (!el) return;
    const { width: cw, height: ch } = el.getBoundingClientRect();
    const [x0, y0, x1, y1] = focus.bbox;
    const bw = Math.max((x1 - x0) * width, 4);
    const bh = Math.max((y1 - y0) * height, 4);
    const s = Math.min(MAX_SCALE, (0.4 * cw) / bw, (0.4 * ch) / bh);
    const cx = ((x0 + x1) / 2) * width;
    const cy = ((y0 + y1) / 2) * height;
    apply({ s, x: cw / 2 - cx * s, y: ch / 2 - cy * s }, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus && focus.key]);

  const onPointerDown = (e) => {
    if (e.button !== 0) return;
    const hit = e.target.closest ? e.target.closest("[data-oid]") : null;
    drag.current = {
      x: e.clientX,
      y: e.clientY,
      vx: viewRef.current.x,
      vy: viewRef.current.y,
      oid: hit ? hit.getAttribute("data-oid") : null,
      moved: 0,
    };
    e.currentTarget.setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.x;
    const dy = e.clientY - d.y;
    d.moved = Math.max(d.moved, Math.hypot(dx, dy));
    if (d.moved >= CLICK_PX) apply({ s: viewRef.current.s, x: d.vx + dx, y: d.vy + dy });
  };
  const onPointerUp = (e) => {
    const d = drag.current;
    drag.current = null;
    if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId);
    if (d && d.moved < CLICK_PX && onSelect) onSelect(d.oid); // null = clicked empty paper: clear selection
  };

  const centre = () => {
    const r = boxRef.current.getBoundingClientRect();
    return [r.width / 2, r.height / 2];
  };

  return (
    <div className="canvas">
      <div
        ref={boxRef}
        className="canvas-viewport"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={() => (drag.current = null)}
      >
        <div
          className={animate ? "canvas-stage animate" : "canvas-stage"}
          style={{
            width,
            height,
            transform: `translate(${view.x}px, ${view.y}px) scale(${view.s})`,
          }}
        >
          {underlay && (
            <img
              className="canvas-underlay"
              src={underlay}
              width={width}
              height={height}
              style={{ opacity: underOpacity }}
              alt=""
              draggable={false}
            />
          )}
          {src && (
            <img
              className={underlay ? "canvas-image multiply" : "canvas-image"}
              src={src}
              width={width}
              height={height}
              alt="drawing sheet"
              draggable={false}
            />
          )}
          <svg className="canvas-overlay" viewBox={`0 0 ${width} ${height}`} width={width} height={height}>
            {overlays.map((o) => {
              if (!o.bbox) return null;
              const [x0, y0, x1, y1] = o.bbox;
              const selected = o.id === selectedId;
              return (
                <rect
                  key={o.id}
                  data-oid={o.id}
                  className={`ov ov-${o.kind}${selected ? " selected" : ""}${o.dashed ? " dashed" : ""}`}
                  x={x0 * width}
                  y={y0 * height}
                  width={Math.max((x1 - x0) * width, 2)}
                  height={Math.max((y1 - y0) * height, 2)}
                  vectorEffect="non-scaling-stroke"
                >
                  {o.label && <title>{o.label}</title>}
                </rect>
              );
            })}
          </svg>
        </div>
      </div>
      <div className="canvas-tools">
        <button onClick={() => fit(true)} title="Fit the whole sheet">
          Fit
        </button>
        <button onClick={() => zoomAt(...centre(), 1.4, true)} title="Zoom in">
          +
        </button>
        <button onClick={() => zoomAt(...centre(), 1 / 1.4, true)} title="Zoom out">
          −
        </button>
        <button onClick={() => zoomAt(...centre(), 1 / viewRef.current.s, true)} title="1 image pixel = 1 screen pixel">
          100%
        </button>
        <span className="zoom-label">{Math.round(view.s * 100)}%</span>
        {underlay && (
          <label className="underlay-slider" title="Opacity of the image underneath">
            {underlayLabel}
            <input
              type="range"
              min="0"
              max="1"
              step="0.05"
              value={underOpacity}
              onChange={(e) => setUnderOpacity(Number(e.target.value))}
            />
          </label>
        )}
      </div>
    </div>
  );
}
