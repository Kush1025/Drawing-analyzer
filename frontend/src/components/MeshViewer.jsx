/**
 * MeshViewer: a three.js 3D viewport for STL / OBJ / PLY meshes.
 *
 * - `models`: [{url, filename, style}] where style is "solid" (shaded) or "ghost" (Rev A shown as a faint outline of
 *   its edges, so Rev B can be seen inside/around it). The file URL (/api/documents/:id/file) has no extension,
 *   so the loader is chosen from the document's `filename`.
 * - `boxes`: 3D diff regions [{bounds: [[x,y,z],[x,y,z]], kind: "added"|"removed", label}] drawn as wire boxes.
 * - `showGhost` / `showBoxes` toggle those layers without reloading anything.
 * The camera orbits with the mouse (OrbitControls: drag = rotate, right-drag = pan, wheel = zoom) and starts
 * fitted to the models. CAD meshes are Z-up, so the camera's "up" is +Z and the grid lies in the XY plane.
 * Everything (renderer, controls, geometries, materials, the animation loop) is cleaned up on unmount.
 */
import React, { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { OBJLoader } from "three/examples/jsm/loaders/OBJLoader.js";
import { PLYLoader } from "three/examples/jsm/loaders/PLYLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";

const BOX_COLOURS = { added: 0x2f9e44, removed: 0xd9480f };

async function loadModel(url, filename) {
  const ext = (filename.split(".").pop() || "").toLowerCase();
  if (ext === "stl") return { geometry: await new STLLoader().loadAsync(url) };
  if (ext === "ply") return { geometry: await new PLYLoader().loadAsync(url) };
  if (ext === "obj") return { group: await new OBJLoader().loadAsync(url) };
  throw new Error(`cannot show ".${ext}" files in 3D`);
}

function geometriesOf(loaded) {
  if (loaded.geometry) return [loaded.geometry];
  const out = [];
  loaded.group.traverse((o) => {
    if (o.isMesh && o.geometry) out.push(o.geometry);
  });
  return out;
}

export default function MeshViewer({ models, boxes = [], showGhost = true, showBoxes = true, height = 520 }) {
  const mountRef = useRef(null);
  const ghostGroup = useRef(null);
  const boxGroup = useRef(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(true);

  const modelKey = models.map((m) => `${m.url}|${m.filename}|${m.style}`).join(",");
  const boxKey = JSON.stringify(boxes);

  useEffect(() => {
    const el = mountRef.current;
    let disposed = false;
    let raf = 0;
    setError(null);
    setLoading(true);

    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(el.clientWidth || 600, height);
    el.appendChild(renderer.domElement);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0xf5f6f8);
    const camera = new THREE.PerspectiveCamera(40, (el.clientWidth || 600) / height, 0.01, 1e6);
    camera.up.set(0, 0, 1);
    scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.6);
    sun.position.set(1, -1.5, 2);
    scene.add(sun);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;

    const solid = new THREE.Group();
    const ghost = new THREE.Group();
    const boxesG = new THREE.Group();
    scene.add(solid, ghost, boxesG);
    ghostGroup.current = ghost;
    boxGroup.current = boxesG;
    const disposables = [];

    Promise.all(models.map((m) => loadModel(m.url, m.filename).then((loaded) => ({ m, loaded }))))
      .then((results) => {
        if (disposed) return;
        results.forEach(({ m, loaded }) => {
          geometriesOf(loaded).forEach((g) => {
            if (!g.attributes.normal) g.computeVertexNormals();
            disposables.push(g);
            if (m.style === "ghost") {
              const edges = new THREE.EdgesGeometry(g, 25);
              const mat = new THREE.LineBasicMaterial({ color: 0x5c6370, transparent: true, opacity: 0.55 });
              disposables.push(edges, mat);
              ghost.add(new THREE.LineSegments(edges, mat));
            } else {
              const mat = new THREE.MeshStandardMaterial({
                color: 0x7d9cc0,
                metalness: 0.1,
                roughness: 0.55,
                transparent: models.some((x) => x.style === "ghost"),
                opacity: models.some((x) => x.style === "ghost") ? 0.85 : 1,
              });
              disposables.push(mat);
              solid.add(new THREE.Mesh(g, mat));
            }
          });
        });
        boxes.forEach((b) => {
          const box = new THREE.Box3(new THREE.Vector3(...b.bounds[0]), new THREE.Vector3(...b.bounds[1]));
          const helper = new THREE.Box3Helper(box, BOX_COLOURS[b.kind] || 0xf08c00);
          disposables.push(helper.geometry, helper.material);
          boxesG.add(helper);
        });

        // Fit the camera and lay a grid under the models.
        const all = new THREE.Box3().setFromObject(solid).union(new THREE.Box3().setFromObject(ghost));
        const size = all.getSize(new THREE.Vector3());
        const centre = all.getCenter(new THREE.Vector3());
        const radius = Math.max(size.length() / 2, 1);
        const grid = new THREE.GridHelper(radius * 4, 20, 0xb8bec8, 0xdde1e7);
        grid.rotation.x = Math.PI / 2;
        grid.position.set(centre.x, centre.y, all.min.z);
        disposables.push(grid.geometry, grid.material);
        scene.add(grid);
        camera.position.set(centre.x + radius * 1.6, centre.y - radius * 2.2, centre.z + radius * 1.4);
        camera.near = radius / 100;
        camera.far = radius * 100;
        camera.updateProjectionMatrix();
        controls.target.copy(centre);
        controls.update();
        ghost.visible = showGhost;
        boxesG.visible = showBoxes;
        setLoading(false);
      })
      .catch((err) => {
        if (!disposed) {
          setError(err.message || String(err));
          setLoading(false);
        }
      });

    const tick = () => {
      raf = requestAnimationFrame(tick);
      controls.update();
      renderer.render(scene, camera);
    };
    tick();

    const ro = new ResizeObserver(() => {
      const w = el.clientWidth;
      if (!w) return;
      renderer.setSize(w, height);
      camera.aspect = w / height;
      camera.updateProjectionMatrix();
    });
    ro.observe(el);

    return () => {
      disposed = true;
      cancelAnimationFrame(raf);
      ro.disconnect();
      controls.dispose();
      disposables.forEach((d) => d.dispose && d.dispose());
      renderer.dispose();
      if (renderer.domElement.parentNode === el) el.removeChild(renderer.domElement);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modelKey, boxKey, height]);

  useEffect(() => {
    if (ghostGroup.current) ghostGroup.current.visible = showGhost;
    if (boxGroup.current) boxGroup.current.visible = showBoxes;
  }, [showGhost, showBoxes]);

  return (
    <div className="mesh-viewer" style={{ height }}>
      <div ref={mountRef} className="mesh-mount" />
      {loading && <div className="mesh-status">Loading 3D model…</div>}
      {error && <div className="mesh-status error">{error}</div>}
      <div className="mesh-hint">Drag to rotate · right-drag to pan · wheel to zoom</div>
    </div>
  );
}
