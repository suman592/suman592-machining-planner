"""Geometry: load a CAD model and describe every face of its B-rep.

All lengths are millimetres. Face ids are 0-based indexes into the shape's
indexed face map, so they are stable for a given shape.
"""
from __future__ import annotations

import math
import pathlib
from dataclasses import dataclass, field

import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Torus
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.IGESControl import IGESControl_Reader
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedMapOfShape
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

STEP_EXT = {".step", ".stp"}
IGES_EXT = {".iges", ".igs"}
MESH_DEFLECTION = 0.03
MESH_ANGLE = 0.25


@dataclass
class FaceRec:
    id: int
    kind: str  # plane | cylinder | cone | torus | free
    area: float
    bbox: tuple  # xmin, ymin, zmin, xmax, ymax, zmax
    centre: tuple  # a point ON the face
    normal: tuple | None = None  # outward normal for planes
    axis: tuple | None = None  # unit axis for cylinders / cones / tori
    origin: tuple | None = None  # a point on the axis
    radius: float | None = None
    span_deg: float | None = None
    concave: bool | None = None
    semi_angle_deg: float | None = None
    rmin: float | None = None
    rmax: float | None = None
    axial: tuple | None = None  # (tmin, tmax) extent along the axis from origin
    face: object = field(default=None, repr=False)


def load_shape(path) -> object:
    """Read STEP/STP/IGES/IGS into one shape in millimetres. Raises ValueError on failure."""
    path = pathlib.Path(path)
    ext = path.suffix.lower()
    if ext in STEP_EXT:
        reader = STEPControl_Reader()
    elif ext in IGES_EXT:
        reader = IGESControl_Reader()
    else:
        raise ValueError(f"Unsupported file type '{ext}'. Use STEP, STP, IGES or IGS.")
    try:
        status = reader.ReadFile(str(path))
    except Exception as exc:  # OCC raises on garbage input
        raise ValueError("The file could not be read as a CAD model.") from exc
    if status != IFSelect_RetDone:
        raise ValueError("The file could not be read as a CAD model.")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape is None or shape.IsNull():
        raise ValueError("The file contains no solid geometry.")
    face_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, face_map)
    if face_map.Extent() == 0:
        raise ValueError("The file contains no faces.")
    return shape


def bounding_box(shape) -> tuple:
    b = Bnd_Box()
    BRepBndLib.Add_s(shape, b)
    lo, hi = b.CornerMin(), b.CornerMax()
    return (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z())


def face_map(shape) -> TopTools_IndexedMapOfShape:
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, m)
    return m


def mesh_shape(shape) -> None:
    BRepMesh_IncrementalMesh(shape, MESH_DEFLECTION, False, MESH_ANGLE, True)


ensure_mesh = mesh_shape


def iter_faces(shape):
    m = face_map(shape)
    for i in range(1, m.Extent() + 1):
        yield TopoDS.Face(m.FindKey(i))


def triangulation(face):
    """Return (points Nx3, triangles Mx3 0-based, correctly oriented) or (None, None)."""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return None, None
    tr = loc.Transformation()
    pts = np.array([[p.X(), p.Y(), p.Z()] for p in (tri.Node(i).Transformed(tr) for i in range(1, tri.NbNodes() + 1))])
    tris = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype=np.int64) - 1
    if face.Orientation() == TopAbs_REVERSED:
        tris = tris[:, [0, 2, 1]]
    return pts, tris


def _bbox(face) -> tuple:
    b = Bnd_Box()
    BRepBndLib.Add_s(face, b)
    lo, hi = b.CornerMin(), b.CornerMax()
    return (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z())


def _point_on_face(pts, tris) -> tuple:
    a, b, c = pts[tris[:, 0]], pts[tris[:, 1]], pts[tris[:, 2]]
    areas = np.linalg.norm(np.cross(b - a, c - a), axis=1)
    k = int(np.argmax(areas))
    return tuple(float(v) for v in (a[k] + b[k] + c[k]) / 3.0)


def _axis_extent(pts, origin, axis):
    t = (pts - np.array(origin)) @ np.array(axis)
    return float(t.min()), float(t.max())


def face_table(shape) -> list[FaceRec]:
    mesh_shape(shape)
    fmap = face_map(shape)
    out = []
    for i in range(1, fmap.Extent() + 1):
        f = TopoDS.Face(fmap.FindKey(i))
        a = BRepAdaptor_Surface(f)
        t = a.GetType()
        g = GProp_GProps()
        BRepGProp.SurfaceProperties_s(f, g)
        pts, tris = triangulation(f)
        centre = _point_on_face(pts, tris) if pts is not None and len(tris) else (0.0, 0.0, 0.0)
        rec = FaceRec(id=i - 1, kind="free", area=g.Mass(), bbox=_bbox(f), centre=centre, face=f)
        rev = f.Orientation() == TopAbs_REVERSED
        if t == GeomAbs_Plane:
            n = a.Plane().Axis().Direction()
            if rev:
                n.Reverse()
            rec.kind, rec.normal = "plane", (n.X(), n.Y(), n.Z())
        elif t in (GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Torus):
            surf = a.Cylinder() if t == GeomAbs_Cylinder else a.Cone() if t == GeomAbs_Cone else a.Torus()
            ax = surf.Axis()
            d, o = ax.Direction(), ax.Location()
            rec.axis, rec.origin = (d.X(), d.Y(), d.Z()), (o.X(), o.Y(), o.Z())
            rec.span_deg = abs(a.LastUParameter() - a.FirstUParameter()) * 180.0 / math.pi
            u = (a.FirstUParameter() + a.LastUParameter()) / 2
            v = (a.FirstVParameter() + a.LastVParameter()) / 2
            p, du, dv = gp_Pnt(), gp_Vec(), gp_Vec()
            a.D1(u, v, p, du, dv)
            nrm = du.Crossed(dv)
            if rev:
                nrm.Reverse()
            radial = gp_Vec(o, p)
            radial = radial - gp_Vec(d) * radial.Dot(gp_Vec(d))
            rec.concave = bool(nrm.Dot(radial) < 0)
            if pts is not None:
                rel = pts - np.array(rec.origin)
                ad = np.array(rec.axis)
                rr = np.linalg.norm(rel - np.outer(rel @ ad, ad), axis=1)
                rec.rmin, rec.rmax = float(rr.min()), float(rr.max())
                rec.axial = _axis_extent(pts, rec.origin, rec.axis)
            if t == GeomAbs_Cylinder:
                rec.kind, rec.radius = "cylinder", surf.Radius()
            elif t == GeomAbs_Cone:
                rec.kind, rec.semi_angle_deg = "cone", abs(math.degrees(surf.SemiAngle()))
            else:
                rec.kind, rec.radius = "torus", surf.MinorRadius()
        out.append(rec)
    return out


class RayCaster:
    """Re-usable ray caster over one shape (loading the intersector is the costly part)."""

    def __init__(self, shape):
        self.shape = shape
        self.ix = IntCurvesFace_ShapeIntersector()
        self.ix.Load(shape, 1e-6)
        self.fmap = face_map(shape)

    def hit(self, point, direction, eps=1e-3):
        d = np.array(direction, dtype=float)
        d = d / np.linalg.norm(d)
        p = np.array(point, dtype=float) + d * eps
        self.ix.Perform(gp_Lin(gp_Pnt(*p), gp_Dir(*d)), 0.0, 1e6)
        best = None
        for i in range(1, self.ix.NbPnt() + 1):
            w = self.ix.WParameter(i)
            if w > 1e-7 and (best is None or w < best[0]):
                best = (w, self.fmap.FindIndex(self.ix.Face(i)) - 1)
        if best is None:
            return None
        return (best[0] + eps, best[1])


THIN_REPORT = 1.0     # mm: walls thinner than this are listed (assessment flags < 0.5)


def geometry_check(shape, faces, caster: "RayCaster | None" = None, skip: set | None = None) -> dict:
    """Is the model a valid closed solid, and where is it thinner than THIN_REPORT (ray from each flat face inward)?"""
    try:
        valid = bool(BRepCheck_Analyzer(shape).IsValid())
    except Exception:  # noqa: BLE001
        valid = False
    ex, n_solid = TopExp_Explorer(shape, TopAbs_SOLID), 0
    while ex.More():
        n_solid += 1
        ex.Next()
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    volume = g.Mass()
    thin = []
    if n_solid and volume > 0:
        rc = caster or RayCaster(shape)
        for f in faces:
            if f.kind != "plane" or f.area < 1.0 or f.normal is None or f.id in (skip or ()):   # not engraving
                continue
            h = rc.hit(f.centre, tuple(-c for c in f.normal))
            if h and h[0] < THIN_REPORT:
                thin.append({"face": f.id, "opposite": h[1], "thickness": round(h[0], 3)})
    return {"valid": valid, "solid": n_solid > 0 and volume > 0, "solids": n_solid, "volume": round(volume, 2),
            "thin_walls": sorted(thin, key=lambda w: w["thickness"])}


def ray_hit(shape, point, direction):
    """Distance and face id of the first face hit from `point` along `direction`, or None."""
    return RayCaster(shape).hit(point, direction)


def adjacency(shape) -> dict[int, set[int]]:
    """Face id -> ids of the faces sharing an edge with it (ids as in face_table)."""
    from OCP.OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as EMap
    from OCP.TopAbs import TopAbs_EDGE
    fmap = face_map(shape)
    em = EMap()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, em)
    out: dict[int, set[int]] = {i: set() for i in range(fmap.Extent())}
    for k in range(1, em.Extent() + 1):
        ids = sorted({fmap.FindIndex(f) - 1 for f in em.FindFromIndex(k)} - {-1})
        for a in ids:
            out[a].update(b for b in ids if b != a)
    return out
