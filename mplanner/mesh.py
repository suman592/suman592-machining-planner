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
from OCP.TopoDS import TopoDS

from .geometry import TopTools_IndexedMapOfShape, triangulation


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


def merge_meshes(bufs: list[bytes]) -> tuple[bytes, list[dict]]:
    """Concatenate MPM1 meshes (one per assembly instance) into one, with each part's face, vertex and
    edge-segment ranges so the viewer can move parts independently (exploded view)."""
    pos, idx, starts, edges, ranges = [], [], [0], [], []
    nv = nt = nf = ne = 0
    for b in bufs:
        m = decode_mesh(b)
        p, i, s, e = m["positions"], m["indices"], m["face_starts"], m["edges"]
        pos.append(p)
        idx.append(i + nv)
        starts.extend((s[1:] + nt).tolist())
        edges.append(e)
        ranges.append({"faces": [nf, nf + len(s) - 1], "verts": [nv, nv + len(p)], "edges": [ne, ne + len(e)]})
        nv, nt, nf, ne = nv + len(p), nt + len(i), nf + len(s) - 1, ne + len(e)
    P = np.concatenate(pos).astype(np.float32) if pos else np.zeros((0, 3), np.float32)
    Ix = np.concatenate(idx).astype(np.uint32) if idx else np.zeros((0, 3), np.uint32)
    E = np.concatenate(edges).astype(np.float32) if edges else np.zeros((0, 6), np.float32)
    head = b"MPM1" + struct.pack("<4I", nv, nt, nf, ne)
    return head + P.tobytes() + Ix.tobytes() + np.asarray(starts, np.uint32).tobytes() + E.tobytes(), ranges
