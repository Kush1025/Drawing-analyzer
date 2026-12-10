"""3D mesh analysis (STL, OBJ, PLY) with trimesh.

Meshes have no text to extract, so "ingest" for a mesh is just measuring it:
- extents: size of the axis-aligned bounding box (x, y, z); bounds: its min and max corners
- volume: enclosed volume. Only meaningful for a closed ("watertight") mesh, so ``volume_reliable`` says whether
  to trust it.
- area: total surface area; centroid; number of triangles and vertices.

The 3D diff (Phase 9) compares these numbers and samples the surfaces; the frontend shows the mesh itself.
"""
from pathlib import Path

import trimesh

MESH_EXT = {".stl", ".obj", ".ply"}


def _r(values, nd=4):
    return [round(float(v), nd) for v in values]


def analyze_mesh(path) -> dict:
    path = Path(path)
    if path.suffix.lower() not in MESH_EXT:
        raise ValueError(f"not a mesh file: {path.name}")
    mesh = trimesh.load(path, force="mesh")
    if mesh.is_empty:
        raise ValueError(f"mesh has no geometry: {path.name}")
    return {
        "extents": _r(mesh.extents),
        "bounds": [_r(mesh.bounds[0]), _r(mesh.bounds[1])],
        "centroid": _r(mesh.centroid),
        "volume": round(float(mesh.volume), 3),
        "volume_reliable": bool(mesh.is_watertight),
        "area": round(float(mesh.area), 3),
        "watertight": bool(mesh.is_watertight),
        "triangles": int(len(mesh.faces)),
        "vertices": int(len(mesh.vertices)),
    }
