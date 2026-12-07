"""Compact binary mesh for the viewer.

Layout (little endian): b'MPM1', uint32 n_vertices, n_triangles, n_faces, n_edge_segments,
float32 positions[n_vertices*3], uint32 indices[n_triangles*3], uint32 face_starts[n_faces+1]
(first triangle of each face, plus the total), float32 edges[n_edge_segments*6].
"""
from __future__ import annotations

import struct

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.GCPnts import GCPnts_TangentialDeflection
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp

from .geometry import TopTools_IndexedMapOfShape, triangulation
from OCP.TopoDS import TopoDS


def build_mesh(shape, faces) -> bytes:
    pos, idx, starts = [], [], [0]
    base = 0
    for f in faces:
        pts, tris = triangulation(f.face)
        if pts is None:
            starts.append(starts[-1])
            continue
        pos.append(pts.astype(np.float32))
        idx.append((tris + base).astype(np.uint32))
        base += len(pts)
        starts.append(starts[-1] + len(tris))
    positions = np.concatenate(pos) if pos else np.zeros((0, 3), np.float32)
    indices = np.concatenate(idx) if idx else np.zeros((0, 3), np.uint32)
    emap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, emap)
    segs = []
    for i in range(1, emap.Extent() + 1):
        try:
            c = BRepAdaptor_Curve(TopoDS.Edge(emap.FindKey(i)))
            d = GCPnts_TangentialDeflection(c, 0.15, 0.02)
            p = [d.Value(j) for j in range(1, d.NbPoints() + 1)]
        except Exception:
            continue
        for a, b in zip(p[:-1], p[1:]):
            segs.append((a.X(), a.Y(), a.Z(), b.X(), b.Y(), b.Z()))
    edges = np.asarray(segs, np.float32).reshape(-1, 6)
    head = b"MPM1" + struct.pack("<4I", len(positions), len(indices), len(starts) - 1, len(edges))
    return head + positions.tobytes() + indices.tobytes() + np.asarray(starts, np.uint32).tobytes() + edges.tobytes()


def decode_mesh(buf: bytes) -> dict:
    assert buf[:4] == b"MPM1"
    nv, nt, nf, ne = struct.unpack("<4I", buf[4:20])
    o = 20
    positions = np.frombuffer(buf, np.float32, nv * 3, o).reshape(-1, 3)
    o += nv * 12
    indices = np.frombuffer(buf, np.uint32, nt * 3, o).reshape(-1, 3)
    o += nt * 12
    starts = np.frombuffer(buf, np.uint32, nf + 1, o)
    o += (nf + 1) * 4
    edges = np.frombuffer(buf, np.float32, ne * 6, o).reshape(-1, 6)
    return {"positions": positions, "indices": indices, "face_starts": starts, "edges": edges}
