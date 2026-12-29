"""Job setup before CAM: the raw stock, and the work / machine coordinate systems (WCS / MCS) of every setup.

Structure follows the Setup dialog of Autodesk Fusion's Manufacture workspace:

stock   one raw body for the job, defined in the axes of the first setup: relative / fixed size box, cylinder or
        tube, a near-net contour (casting / forging: the part outline plus an allowance) or an uploaded solid.
        Any generated stock can carry a dovetail clamping base below it. Later setups start from the stock the
        earlier ones left ("from preceding setup") unless that is switched off.
WCS     per clamping: axis orientation (automatic = Z along the tool, or Z & X / Z & Y / X & Y picked from faces and
        model axes, with flips) and origin (stock box point, model box point, model origin or a picked point), with
        its work-offset register G54 … G59, G54.1 Pn. A tilted (3+2) setup on a 5-axis machine shares the WCS of a
        clamping and reaches its plane through G68.2.
MCS     machine zero at the home position (positive end of every axis, so positions run from 0 to -travel). The
        work-offset register values place each WCS on the table; stock and programs are checked against the travel.

The toolpath engine keeps its own frame per setup (camgeo.make_frame: Z = tool axis, Z0 = part top). Only the
post-processor, the reports and the 3D view convert to the WCS, so a datum change never alters a toolpath.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
from pydantic import BaseModel, Field, field_validator

from .camgeo import Frame, make_frame
from .geometry import MESH_DEFLECTION, ensure_mesh, triangulation

MODES = {
    "relative_box": "Relative size box", "fixed_box": "Fixed size box",
    "relative_cylinder": "Relative size cylinder", "fixed_cylinder": "Fixed size cylinder",
    "relative_tube": "Relative size tube", "fixed_tube": "Fixed size tube",
    "contour": "Contour + allowance (casting / forging)", "solid": "From solid (uploaded casting / forging)",
}
AXES = {"+X": (1, 0, 0), "-X": (-1, 0, 0), "+Y": (0, 1, 0), "-Y": (0, -1, 0), "+Z": (0, 0, 1), "-Z": (0, 0, -1)}
WCS_CODES = [f"G{n}" for n in range(54, 60)] + [f"G54.1 P{n}" for n in range(1, 49)]
PARALLEL = 1 - 1e-7            # cos of 0.026°: closer than this the tool axis is the WCS Z
MAX_SIZE = 5000.0


class SetupError(ValueError):
    """The job setup cannot be used; the message says what to change."""


def wcs_code(k: int) -> str:
    return WCS_CODES[min(k, len(WCS_CODES) - 1)]


# ---------------- configuration ----------------
class Dovetail(BaseModel):
    on: bool = False
    width: float = Field(20.0, gt=0, le=MAX_SIZE)        # widest dimension (at the free end)
    height: float = Field(4.0, gt=0, le=200)
    angle: float = Field(60.0, ge=30, le=85)             # flank angle from the base plane
    along: Literal["X", "Y"] = "X"
    length: float | None = Field(None, gt=0, le=MAX_SIZE)      # None = full stock length
    offset: float | None = Field(None, ge=-MAX_SIZE, le=MAX_SIZE)   # across the dovetail, from the stock centre


class StockDef(BaseModel):
    mode: Literal["relative_box", "fixed_box", "relative_cylinder", "fixed_cylinder", "relative_tube", "fixed_tube",
                  "contour", "solid"] = "relative_box"
    offset_mode: Literal["none", "simple", "all"] = "none"
    sides: float = Field(0.0, ge=0, le=500)
    top: float = Field(0.0, ge=0, le=500)
    bottom: float = Field(0.0, ge=0, le=500)
    xn: float = Field(0.0, ge=0, le=500)
    xp: float = Field(0.0, ge=0, le=500)
    yn: float = Field(0.0, ge=0, le=500)
    yp: float = Field(0.0, ge=0, le=500)
    round_up: float = Field(0.0, ge=0, le=100)
    # fixed sizes
    width: float | None = Field(None, gt=0, le=MAX_SIZE)
    depth: float | None = Field(None, gt=0, le=MAX_SIZE)
    height: float | None = Field(None, gt=0, le=MAX_SIZE)
    pos_x: Literal["min", "center", "max"] = "center"          # which part side the stock is referenced to
    pos_y: Literal["min", "center", "max"] = "center"
    pos_z: Literal["min", "center", "max"] = "center"
    off_x: float = Field(0.0, ge=-MAX_SIZE, le=MAX_SIZE)
    off_y: float = Field(0.0, ge=-MAX_SIZE, le=MAX_SIZE)
    off_z: float = Field(0.0, ge=-MAX_SIZE, le=MAX_SIZE)
    # round stock
    axis: Literal["X", "Y", "Z"] = "Z"
    diameter: float | None = Field(None, gt=0, le=MAX_SIZE)
    inner_diameter: float | None = Field(None, gt=0, le=MAX_SIZE)
    length: float | None = Field(None, gt=0, le=MAX_SIZE)
    # contour
    fill_holes: bool = True
    smooth: float = Field(3.0, ge=0, le=50)                    # notches narrower than 2 × this are bridged
    # solid
    align: Literal["as_modelled", "center"] = "as_modelled"
    dovetail: Dovetail = Field(default_factory=Dovetail)


class Pick(BaseModel):
    type: Literal["axis", "face"] = "axis"
    value: str = "+Z"

    @field_validator("value", mode="before")
    @classmethod
    def _text(cls, v):
        return str(v)


class WcsDef(BaseModel):
    orientation: Literal["auto", "model", "zx", "zy", "xy"] = "auto"
    z: Pick | None = None
    x: Pick | None = None
    y: Pick | None = None
    flip_z: bool = False
    flip_x: bool = False
    origin: Literal["auto", "stock_box", "model_box", "model_origin", "point"] = "auto"
    box_point: tuple[Literal[-1, 0, 1], Literal[-1, 0, 1], Literal[-1, 0, 1]] = (-1, -1, 1)
    point: tuple[float, float, float] | None = None            # model coordinates
    point_face: int | None = None                              # the face it was picked on (shown in the UI)
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)       # shift of the origin along the WCS axes
    code: str | None = None                                    # G54 … ; None = automatic
    base: str | None = None                                    # clamping (setup id); None = automatic, "own" = new
    mcs: tuple[float, float, float] | None = None              # MCS position of the WCS origin (register); None = centred

    @field_validator("code")
    @classmethod
    def _code(cls, v):
        if v in (None, ""):
            return None
        v = " ".join(v.upper().split())
        if v not in WCS_CODES:
            raise ValueError("Work offset must be G54 to G59 or G54.1 P1 to P48.")
        return v


class TableDef(BaseModel):
    fixture_height: float = Field(60.0, ge=0, le=1000)         # table to the underside of the stock
    nose_gap: float = Field(150.0, ge=0, le=1500)              # spindle nose to table at the lowest Z
    holder_gauge: float = Field(100.0, ge=0, le=500)           # holder gauge length above the tool stick-out


class JobSetup(BaseModel):
    stock: StockDef = Field(default_factory=StockDef)
    wcs: dict[str, WcsDef] = Field(default_factory=dict)
    carry_over: bool = True
    stock_ops: bool = True                                     # add facing / outside-contour roughing for allowance
    table: TableDef = Field(default_factory=TableDef)


# ---------------- meshes ----------------
@dataclass
class Mesh:
    pts: np.ndarray
    tris: np.ndarray

    @classmethod
    def of(cls, shape) -> "Mesh":
        from .geometry import iter_faces
        ensure_mesh(shape)
        P, T, n = [], [], 0
        for f in iter_faces(shape):
            p, t = triangulation(f)
            if p is None or not len(t):
                continue
            P.append(p)
            T.append(t + n)
            n += len(p)
        if not P:
            raise SetupError("The stock body has no surface.")
        return cls(np.vstack(P), np.vstack(T))


def part_mesh(an) -> Mesh:
    P, T, n = [], [], 0
    for f in an.faces:
        p, t = triangulation(f.face)
        if p is None or not len(t):
            continue
        P.append(p)
        T.append(t + n)
        n += len(p)
    return Mesh(np.vstack(P), np.vstack(T))


def silhouette(mesh: Mesh, R: np.ndarray, grow: float = 0.0):
    """Outline of the body seen along the Z axis of R (rows = axes), as a shapely geometry in that XY plane."""
    import shapely
    P = mesh.pts @ R.T
    tri = P[mesh.tris][:, :, :2]
    a = (tri[:, 1, 0] - tri[:, 0, 0]) * (tri[:, 2, 1] - tri[:, 0, 1]) - \
        (tri[:, 1, 1] - tri[:, 0, 1]) * (tri[:, 2, 0] - tri[:, 0, 0])
    tri = tri[a > 1e-7]                                       # the faces turned to the viewer cover the outline
    if not len(tri):
        raise SetupError("The part has no outline along this axis.")
    g = shapely.union_all(shapely.polygons(tri), grid_size=1e-4)
    return g.buffer(0.02).buffer(grow - 0.02) if grow else g.buffer(0.02).buffer(-0.02)


# ---------------- axes ----------------
def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    if n < 1e-9:
        raise SetupError("The picked direction has no length.")
    return v / n


def _direction(pick: Pick, an, what: str) -> np.ndarray:
    if pick.type == "axis":
        if pick.value not in AXES:
            raise SetupError(f"{what}: unknown model axis {pick.value}.")
        return np.asarray(AXES[pick.value], float)
    try:
        f = an.faces[int(pick.value)]
        if int(pick.value) < 0:
            raise IndexError
    except (ValueError, IndexError):
        raise SetupError(f"{what}: face {pick.value} does not exist on this part.")
    v = f.normal if f.kind == "plane" and f.normal is not None else f.axis
    if v is None:
        raise SetupError(f"{what}: pick a flat face or a cylindrical / conical face (it has an axis).")
    return _unit(v)


def _basis(z, x=None, y=None) -> np.ndarray:
    """Right-handed axes with Z exact and X (or Y) as close to the picked direction as Z allows."""
    z = _unit(z)
    ref = x if x is not None else y
    p = np.asarray(ref, float) - np.dot(ref, z) * z
    if np.linalg.norm(p) < 1e-3:
        raise SetupError("The two picked axes are parallel: pick another direction.")
    p = _unit(p)
    X = p if x is not None else np.cross(p, z)
    return np.vstack([X, np.cross(z, X), z])


def axes_of(d: WcsDef, approach, an) -> np.ndarray:
    """WCS axes as rows (X, Y, Z) in model coordinates."""
    if d.orientation == "auto":
        R = make_frame(approach, [0, 0, 0, 1, 1, 1]).R
    elif d.orientation == "model":
        R = np.eye(3)
    else:
        need = {"zx": ("z", "x"), "zy": ("z", "y"), "xy": ("x", "y")}[d.orientation]
        v = {}
        for k in need:
            p = getattr(d, k)
            if p is None:
                raise SetupError(f"Pick the {k.upper()} axis.")
            v[k] = _direction(p, an, f"{k.upper()} axis")
        if d.orientation == "zx":
            R = _basis(v["z"], x=v["x"])
        elif d.orientation == "zy":
            R = _basis(v["z"], y=v["y"])
        else:                                                # X exact, Y as close as possible
            X = _unit(v["x"])
            Y = v["y"] - np.dot(v["y"], X) * X
            if np.linalg.norm(Y) < 1e-3:
                raise SetupError("The two picked axes are parallel: pick another direction.")
            Y = _unit(Y)
            R = np.vstack([X, Y, np.cross(X, Y)])
    X, Y, Z = R
    if d.flip_z:                                             # like Fusion: Z and Y turn round, X stays
        Z, Y = -Z, -Y
    if d.flip_x:                                             # X and Y turn round, Z stays
        X, Y = -X, -Y
    return np.vstack([X, Y, Z])


# ---------------- stock ----------------
@dataclass
class Stock:
    shape: object
    mesh: Mesh
    R: np.ndarray                       # axes the stock was defined in
    label: str
    dims: dict
    volume: float                       # mm³
    part_volume: float
    warnings: list = field(default_factory=list)
    plain: bool = False                 # exactly the part's bounding box: nothing extra to remove

    def bounds(self, R) -> tuple[np.ndarray, np.ndarray]:
        q = self.mesh.pts @ np.asarray(R).T
        return q.min(0), q.max(0)

    def top_above(self, frame: Frame) -> float:
        """Highest stock point above the part top (Z0 of the setup's toolpath frame)."""
        return float(frame.local(self.mesh.pts)[:, 2].max())

    def summary(self) -> dict:
        return {"label": self.label, "dims": self.dims, "volume_cm3": round(self.volume / 1000, 2),
                "part_cm3": round(self.part_volume / 1000, 2),
                "utilisation_pct": round(100 * self.part_volume / self.volume, 1) if self.volume else None,
                "warnings": self.warnings, "plain": self.plain}


def load_solid(data: bytes, filename: str):
    """STEP / IGES bytes of a casting or forging → solid. The temporary file is removed at once."""
    import pathlib
    import tempfile

    from .geometry import load_shape
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / ("stock" + pathlib.Path(filename).suffix.lower())
        p.write_bytes(data)
        shape = load_shape(p)
    if _volume(shape) < 1.0:
        raise ValueError("The stock file has no solid body: export the casting / forging as a solid, not as surfaces.")
    return shape


def _volume(shape) -> float:
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, g)
    return abs(g.Mass())


def _to_model(shape, R, shift=(0.0, 0.0, 0.0)):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf
    M, t = np.asarray(R).T, gp_Trsf()
    t.SetValues(*[float(v) for i in range(3) for v in (M[i][0], M[i][1], M[i][2], shift[i])])
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def _box(lo, hi):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    return BRepPrimAPI_MakeBox(gp_Pnt(*map(float, lo)), gp_Pnt(*map(float, hi))).Shape()


def _cylinder(axis: int, c, a0, a1, dia):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    p = np.array(c, float)
    p[axis] = a0
    d = np.eye(3)[axis]
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(*map(float, p)), gp_Dir(*map(float, d))), float(dia) / 2,
                                    float(a1 - a0)).Shape()


def _polygon_prism(poly, z0, z1):
    """Prism of a shapely polygon (with holes) between two heights."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.TopoDS import TopoDS
    from shapely.geometry.polygon import orient
    poly = orient(poly, 1.0)

    def wire(ring):
        w = BRepBuilderAPI_MakePolygon()
        for x, y in list(ring.coords)[:-1]:
            w.Add(gp_Pnt(float(x), float(y), float(z0)))
        w.Close()
        return w.Wire()
    mf = BRepBuilderAPI_MakeFace(wire(poly.exterior), True)
    for h in poly.interiors:
        mf.Add(TopoDS.Wire(wire(h)))
    return BRepPrimAPI_MakePrism(mf.Face(), gp_Vec(0, 0, float(z1 - z0))).Shape()


def _fuse(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    f = BRepAlgoAPI_Fuse(a, b)
    if not f.IsDone():
        raise SetupError("The dovetail could not be joined to the stock.")
    return f.Shape()


def _add_dovetail(shape, d: Dovetail, lo, hi, outline, warnings, dims):
    """Trapezoid clamping base below the stock (widest at the free end), in the stock's own axes."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Pnt, gp_Vec
    from shapely.geometry import box as sbox
    neck = d.width - 2 * d.height / math.tan(math.radians(d.angle))
    if neck < 1.0:
        raise SetupError(f"Dovetail: the neck would be {neck:.1f} mm wide. Make it wider, lower or steeper.")
    a, b = (0, 1) if d.along == "X" else (1, 0)              # a = along, b = across
    L = d.length or float(hi[a] - lo[a])
    ca, cb = (lo[a] + hi[a]) / 2, (lo[b] + hi[b]) / 2

    def neck_box(off):
        r = [0.0] * 4
        r[a], r[a + 2] = ca - L / 2, ca + L / 2
        r[b], r[b + 2] = cb + off - neck / 2, cb + off + neck / 2
        return sbox(*r)
    held = lambda off: neck_box(off).intersection(outline).area  # noqa: E731
    if d.offset is None:                                     # where the neck is carried best
        room = max(float(hi[b] - lo[b]) - neck, 0.0) / 2
        cand = np.linspace(-room, room, 41) if room > 0 else [0.0]
        off = float(max(cand, key=lambda o: (round(held(o), 2), -abs(o))))
    else:
        off = d.offset
    carried = held(off) / (neck * L)
    if carried < 0.02:
        raise SetupError("The dovetail does not touch the stock: change its offset or direction.")
    if carried < 0.7:
        warnings.append(f"Only {100 * carried:.0f} % of the dovetail neck sits under the stock: shorten it, turn it "
                        "(X / Y) or add bottom allowance with a box stock.")
    zt, zb = float(lo[2]), float(lo[2]) - d.height
    prof = [(-neck / 2, zt), (neck / 2, zt), (d.width / 2, zb), (-d.width / 2, zb)]
    w = BRepBuilderAPI_MakePolygon()
    for s, z in prof:
        q = [0.0, 0.0, z]
        q[a], q[b] = ca - L / 2, cb + off + s
        w.Add(gp_Pnt(*map(float, q)))
    w.Close()
    v = [0.0, 0.0, 0.0]
    v[a] = L
    pr = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(w.Wire(), True).Face(), gp_Vec(*map(float, v))).Shape()
    dims["dovetail"] = {"width": round(d.width, 2), "neck": round(neck, 2), "height": round(d.height, 2),
                        "angle": d.angle, "length": round(L, 2), "along": d.along, "offset": round(off, 2),
                        "carried_pct": round(100 * carried)}
    return _fuse(shape, pr)


def _span(lo, hi, size, pos, off, name):
    """Fixed size on one axis, referenced to the part's min side, centre or max side."""
    if size is None:
        raise SetupError(f"Enter the stock {name}.")
    part = hi - lo
    a = {"min": lo + off, "center": (lo + hi) / 2 - size / 2 + off, "max": hi - size + off}[pos]
    if size + 1e-6 < part:
        raise SetupError(f"The stock {name} {size:g} mm is smaller than the part ({part:.2f} mm).")
    if a > lo + 1e-6 or a + size < hi - 1e-6:
        raise SetupError(f"The part sticks out of the stock in {name}: change the position or the offset.")
    return a, a + size


def build_stock(d: StockDef, an, R0: np.ndarray, solid=None, mesh: Mesh | None = None) -> Stock:
    mesh = mesh or part_mesh(an)
    q = mesh.pts @ R0.T
    lo, hi = q.min(0), q.max(0)
    if np.allclose(np.sort(np.abs(R0), axis=1)[:, :2], 0, atol=1e-9):   # along the model axes: exact B-rep box
        b = np.array(an.result["bbox"], float)
        c = np.array([[x, y, z] for x in b[[0, 3]] for y in b[[1, 4]] for z in b[[2, 5]]]) @ R0.T
        lo, hi = c.min(0), c.max(0)
    warn, dims, plain = [], {}, False
    m = d.mode
    outline = None
    off = {"none": (0,) * 6, "simple": (d.sides, d.sides, d.sides, d.sides, d.bottom, d.top),
           "all": (d.xn, d.xp, d.yn, d.yp, d.bottom, d.top)}[d.offset_mode]
    if m in ("relative_box", "fixed_box"):
        if m == "relative_box":
            a = lo - np.array([off[0], off[2], off[4]])
            b = hi + np.array([off[1], off[3], off[5]])
            if d.round_up > 0:                               # extra goes to both sides in X / Y and below in Z
                size = b - a
                new = np.ceil(size / d.round_up - 1e-9) * d.round_up
                ex = new - size
                a, b = a - ex * [0.5, 0.5, 1.0], b + ex * [0.5, 0.5, 0.0]
        else:
            s = [_span(lo[0], hi[0], d.width, d.pos_x, d.off_x, "width (X)"),
                 _span(lo[1], hi[1], d.depth, d.pos_y, d.off_y, "depth (Y)"),
                 _span(lo[2], hi[2], d.height, d.pos_z, d.off_z, "height (Z)")]
            a, b = np.array([v[0] for v in s]), np.array([v[1] for v in s])
        shape = _box(a, b)
        dims = {"x": b[0] - a[0], "y": b[1] - a[1], "z": b[2] - a[2]}
        plain = bool(np.allclose(a, lo, atol=1e-6) and np.allclose(b, hi, atol=1e-6))
        slo, shi = a, b
        text = f"{dims['x']:.2f} × {dims['y']:.2f} × {dims['z']:.2f} mm"
    elif m in ("relative_cylinder", "fixed_cylinder", "relative_tube", "fixed_tube"):
        ax = "XYZ".index(d.axis)
        u, v = [i for i in range(3) if i != ax]
        c = (lo + hi) / 2
        need = 2 * float(np.hypot(q[:, u] - c[u], q[:, v] - c[v]).max()) + 2 * MESH_DEFLECTION
        if m.startswith("relative"):
            dia = need + 2 * d.sides
            if d.round_up > 0:
                dia = math.ceil(dia / d.round_up - 1e-9) * d.round_up
            a0, a1 = float(lo[ax] - d.bottom), float(hi[ax] + d.top)
        else:
            if d.diameter is None:
                raise SetupError("Enter the stock diameter.")
            dia = d.diameter
            if dia + 0.05 < need:
                raise SetupError(f"The stock Ø{dia:g} is smaller than the part needs along {d.axis} (Ø{need:.2f}).")
            a0, a1 = _span(lo[ax], hi[ax], d.length, d.pos_z, d.off_z, "length")
        shape = _cylinder(ax, c, a0, a1, dia)
        dims = {"dia": dia, "length": a1 - a0, "axis": d.axis}
        text = f"Ø{dia:.2f} × {a1 - a0:.2f} mm, axis {d.axis}"
        if m.endswith("tube"):
            from shapely.geometry import Point
            Ra = np.vstack([np.eye(3)[u], np.eye(3)[v], np.eye(3)[ax]]) @ R0
            if np.linalg.det(Ra) < 0:
                Ra[1] *= -1
            pc = (c @ R0) @ Ra.T
            free = 2 * silhouette(mesh, Ra).distance(Point(pc[0], pc[1]))
            idia = d.inner_diameter if m == "fixed_tube" else free - 2 * d.sides
            if m == "fixed_tube" and idia is None:
                raise SetupError("Enter the tube's inner diameter.")
            if idia > free + 0.05 or idia <= 0:
                raise SetupError(f"The tube bore does not clear the part: the free opening along {d.axis} at the "
                                 f"centre is Ø{free:.2f}. Use a cylinder, or a smaller bore.")
            from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
            shape = BRepAlgoAPI_Cut(shape, _cylinder(ax, c, a0 - 1, a1 + 1, idia)).Shape()
            dims["inner_dia"] = idia
            text = f"Ø{dia:.2f} / Ø{idia:.2f} × {a1 - a0:.2f} mm, axis {d.axis}"
        r = np.full(3, dia / 2)
        slo, shi = c - r, c + r
        slo[ax], shi[ax] = a0, a1
    elif m == "contour":
        g = silhouette(mesh, R0)
        if d.smooth > 0:
            g = g.buffer(d.smooth).buffer(-d.smooth)
        g = g.buffer(d.sides + MESH_DEFLECTION).simplify(0.02)
        if g.geom_type != "Polygon":
            g = max(g.geoms, key=lambda p: p.area)
        if d.fill_holes:
            from shapely.geometry import Polygon
            g = Polygon(g.exterior)
        a0, a1 = float(lo[2] - d.bottom), float(hi[2] + d.top)
        shape = _polygon_prism(g, a0, a1)
        outline = g
        x0, y0, x1, y1 = g.bounds
        slo, shi = np.array([x0, y0, a0]), np.array([x1, y1, a1])
        dims = {"x": x1 - x0, "y": y1 - y0, "z": a1 - a0, "allowance": d.sides}
        text = f"part outline + {d.sides:g} mm, {dims['x']:.1f} × {dims['y']:.1f} × {dims['z']:.1f} mm overall"
        if d.sides < 0.3:
            warn.append("Side allowance below 0.3 mm: a casting or forging needs enough stock to clean up.")
    else:
        if solid is None:
            raise SetupError("Upload the casting / forging model (STEP or IGES) first.")
        shape = solid
        sm = Mesh.of(shape)
        if d.align == "center":
            sq = sm.pts @ R0.T
            mv = ((lo + hi) / 2 - (sq.min(0) + sq.max(0)) / 2 + [d.off_x, d.off_y, d.off_z]) @ R0
        else:
            mv = np.array([d.off_x, d.off_y, d.off_z]) @ R0
        if np.linalg.norm(mv) > 1e-9:
            shape = _to_model(shape, np.eye(3), mv)
        sm = Mesh.of(shape)
        sq = sm.pts @ R0.T
        slo, shi = sq.min(0), sq.max(0)
        dims = dict(zip("xyz", (shi - slo)))
        text = f"{dims['x']:.1f} × {dims['y']:.1f} × {dims['z']:.1f} mm overall"
    if m != "solid":
        if d.dovetail.on:
            from shapely.geometry import box as sbox
            if outline is None:
                outline = sbox(slo[0], slo[1], shi[0], shi[1])
                if m not in ("relative_box", "fixed_box"):
                    raise SetupError("A dovetail base needs a box or contour stock.")
            shape = _add_dovetail(shape, d.dovetail, slo, shi, outline, warn, dims)
            plain = False
            t = dims["dovetail"]
            text += f" + dovetail {t['width']:g} × {t['height']:g} × {t['length']:.0f} mm, {t['angle']:g}°"
            if d.bottom < 1.0:
                warn.append("Less than 1 mm of material between the part and the dovetail: the clamping mark can reach "
                            "the finished part. Add bottom allowance.")
        shape = _to_model(shape, R0)
    pv, sv = _volume(an.shape), _volume(shape)
    if m == "solid":
        out = _outside(an.shape, shape)
        if out is None:
            warn.append("Could not check that the part lies inside the stock body: compare them in the 3D view.")
        elif out > max(0.5, 1e-5 * pv):
            warn.append(f"{out:.1f} mm³ of the finished part lies outside the stock body: align it, or this area will "
                        "not clean up.")
    dims = {k: (round(float(v), 3) if isinstance(v, (int, float, np.floating)) else v) for k, v in dims.items()}
    return Stock(shape, Mesh.of(shape), R0, f"{MODES[m]}: {text}", dims, sv, pv, warn, plain)


def _outside(part, stock):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    try:
        c = BRepAlgoAPI_Cut(part, stock)
        return _volume(c.Shape()) if c.IsDone() else None
    except Exception:  # noqa: BLE001 - a boolean can fail on imported geometry
        return None


# ---------------- datums ----------------
@dataclass
class Datum:
    setup_id: str
    base: str                           # setup whose clamping (and work offset) it uses
    code: str
    R: np.ndarray
    origin: np.ndarray
    frame: Frame                        # the toolpath frame of the setup
    direct: bool                        # tool axis = WCS Z: programmed straight in the WCS; else G68.2 plane
    origin_text: str
    register: np.ndarray = None
    checks: list = field(default_factory=list)

    @property
    def tool_angle(self) -> float:
        c = float(np.clip(self.frame.R[2] @ self.R[2], -1, 1))
        return math.degrees(math.acos(c))

    def local(self, p):
        """Model coordinates → WCS."""
        return (np.asarray(p, float) - self.origin) @ self.R.T

    def program(self, q):
        """Toolpath-frame coordinates → the coordinates written in the NC program."""
        q = np.asarray(q, float)
        return self.local(self.frame.model(q)) if self.direct else q

    @property
    def z_part_top(self) -> float:
        """Z of the part top in program coordinates."""
        return float(self.program(np.zeros(3))[2])

    def plane(self) -> tuple[np.ndarray, np.ndarray]:
        """G68.2: origin of the tilted plane in the WCS and its axes (rows) in WCS coordinates."""
        return self.local(self.frame.origin), self.frame.R @ self.R.T

    def to_dict(self) -> dict:
        M = self.frame.R @ self.R.T                           # program = q @ M + t for direct setups
        t = self.local(self.frame.origin)
        return {"setup": self.setup_id, "base": self.base, "code": self.code, "direct": self.direct,
                "tool_angle": round(self.tool_angle, 3),
                "x": self.R[0].round(6).tolist(), "y": self.R[1].round(6).tolist(), "z": self.R[2].round(6).tolist(),
                "origin": self.origin.round(4).tolist(), "origin_text": self.origin_text,
                "register": self.register.round(3).tolist() if self.register is not None else None,
                "to_program": {"m": (M if self.direct else np.eye(3)).round(9).ravel().tolist(),
                               "t": (t if self.direct else np.zeros(3)).round(6).tolist()},
                "plane": None if self.direct else {"origin": t.round(4).tolist(), "axes": M.round(6).tolist()},
                "checks": self.checks}


SIDE = {0: ("left", "centre", "right"), 1: ("front", "centre", "back"), 2: ("bottom", "centre", "top")}


def _point_text(p) -> str:
    x, y, z = (SIDE[i][p[i] + 1] for i in range(3))
    xy = "centre" if x == y == "centre" else f"{y}-{x}".replace("centre-", "").replace("-centre", "")
    return f"{xy}, {z}"


def resolve_datums(cfg: JobSetup, setups, an, stock: Stock, machine=None, mesh: Mesh | None = None) -> dict[str, Datum]:
    """Datum of every setup. setups: objects or dicts with id, approach (in machining order)."""
    mesh = mesh or part_mesh(an)
    get = lambda s, k: s[k] if isinstance(s, dict) else getattr(s, k)  # noqa: E731
    rows = [(get(s, "id"), np.asarray(get(s, "approach"), float)) for s in setups]
    axes5 = machine is not None and machine.axes >= 5
    tilt = lambda a: 1 - float(np.abs(a / np.linalg.norm(a)).max()) > 1e-6  # noqa: E731
    out: dict[str, Datum] = {}
    ids = [r[0] for r in rows]
    used = {d.code for i, d in cfg.wcs.items() if d.code and i in ids}
    auto = (c for c in WCS_CODES if c not in used)
    first = None
    for sid, ap in rows:
        d = cfg.wcs.get(sid, WcsDef())
        frame = make_frame(ap, an.result["bbox"])
        base = None
        if d.base and d.base not in ("own", sid):
            if d.base not in out:
                raise SetupError(f"{sid}: clamping {d.base} must be an earlier setup.")
            base = out[out[d.base].base]
        elif d.base is None and d.orientation == "auto" and axes5 and tilt(ap):
            # 3+2 on a 5-axis: stay in the clamping, tilt the plane
            base = next((o for o in out.values() if o.base == o.setup_id and
                         float(frame.R[2] @ o.R[2]) > -1e-6), None)
        if base is not None:
            R, O, code, reg, txt = base.R, base.origin, base.code, base.register, base.origin_text
        else:
            R = axes_of(d, ap, an)
            mode = d.origin
            if mode == "auto":                               # raw stock is only there to touch off in the first setup
                mode = "stock_box" if first is None else "model_box"
            bp = np.array(d.box_point, float)
            if mode in ("stock_box", "model_box"):
                if mode == "stock_box":
                    lo, hi = stock.bounds(R)
                    if stock.plain:                          # same box as the part: same corner in any frame
                        lo, hi = _part_box(an, mesh, R)
                else:
                    lo, hi = _part_box(an, mesh, R)
                O = ((lo + hi) / 2 + bp * (hi - lo) / 2) @ R
                txt = f"{'stock' if mode == 'stock_box' else 'part'} box {_point_text(d.box_point)}"
            elif mode == "model_origin":
                O, txt = np.zeros(3), "model origin"
            else:
                if d.point is None:
                    raise SetupError(f"{sid}: pick the origin point.")
                O, txt = np.array(d.point, float), "picked point"
                f = an.faces[d.point_face] if d.point_face is not None and 0 <= d.point_face < len(an.faces) else None
                if f is not None and f.kind in ("cylinder", "cone") and f.axis is not None and f.origin is not None:
                    a = _unit(f.axis)                        # a bore: its centre at the height of the click
                    c = np.asarray(f.origin, float)
                    O, txt = c + a * float((O - c) @ a), "bore centre"
            if any(d.offset):
                O = O + np.array(d.offset, float) @ R
                txt += " shifted " + " ".join(f"{a}{v:+g}" for a, v in zip("XYZ", d.offset) if v)
            code = d.code or next(auto, WCS_CODES[-1])
            reg = np.array(d.mcs, float) if d.mcs else None
        frame_z = frame.R[2]
        dat = Datum(sid, base.setup_id if base is not None else sid, code, R, np.asarray(O, float), frame,
                    float(frame_z @ R[2]) > PARALLEL, txt, reg)
        if machine is not None:
            _place(dat, base, cfg, stock, machine)
        if not dat.direct:
            if not axes5:
                dat.checks.append({"sev": "error", "msg": f"The tool axis is {dat.tool_angle:.1f}° off the WCS Z: a "
                                   f"{machine.axes if machine else 3}-axis machine cannot tilt. Set Z along the tool "
                                   "axis, or choose a 5-axis machine."})
            elif dat.tool_angle > 110.01:
                dat.checks.append({"sev": "error", "msg": f"The tool axis is {dat.tool_angle:.0f}° off the WCS Z: beyond "
                                   "the usual tilt of a 5-axis trunnion (110°). Give this setup its own clamping."})
            elif dat.tool_angle > 90.01:
                dat.checks.append({"sev": "warn", "msg": f"Tool axis {dat.tool_angle:.0f}° off the WCS Z: check the tilt "
                                   "range of the machine."})
        dup = next((o for o in out.values() if o.code == code and o.base != dat.base), None)
        if dup:
            dat.checks.append({"sev": "error", "msg": f"{code} is also used by {dup.setup_id}, which is a different "
                               "clamping: one of the two would run on the wrong datum."})
        out[sid] = dat
        first = first or sid
    return out


def _part_box(an, mesh, R):
    if np.allclose(np.sort(np.abs(R), axis=1)[:, :2], 0, atol=1e-9):
        b = np.array(an.result["bbox"], float)
        q = np.array([[x, y, z] for x in b[[0, 3]] for y in b[[1, 4]] for z in b[[2, 5]]]) @ R.T
    else:
        q = mesh.pts @ R.T
    return q.min(0), q.max(0)


def _place(d: Datum, base, cfg: JobSetup, stock: Stock, machine):
    """Work-offset register: MCS position of the WCS origin (default: stock centred on the table), and travel."""
    lo, hi = stock.bounds(d.R)
    o = d.origin @ d.R.T
    lo, hi = lo - o, hi - o                                  # stock box in the WCS
    T = np.array(machine.travel[:3], float)
    if d.register is None:
        table_z = -(T[2] + cfg.table.nose_gap)               # spindle-nose Z when the nose touches the table
        d.register = np.array([-T[0] / 2 - (lo[0] + hi[0]) / 2, -T[1] / 2 - (lo[1] + hi[1]) / 2,
                               table_z + cfg.table.fixture_height - lo[2]])
    if base is not None:
        return                                               # same clamping: already checked with its base
    for i, k in enumerate("XY"):
        a, b = d.register[i] + lo[i], d.register[i] + hi[i]
        if a < -T[i] - 1e-6 or b > 1e-6:
            d.checks.append({"sev": "error", "msg": f"{d.code} {k}{d.register[i]:.1f}: the stock reaches {k}{a:.1f} … "
                             f"{b:.1f} in machine coordinates, outside the travel ({-T[i]:g} … 0)."})


def check_program(d: Datum, ops, stats: dict, cfg: JobSetup, machine) -> list[dict]:
    """Program envelope in machine coordinates against the travel (tool-length compensated Z; assumed gauge length)."""
    env = (stats or {}).get("envelope") or {}
    if d.register is None or not env or not d.direct:
        return []
    T, out = np.array(machine.travel[:3], float), []
    for i, k in enumerate("XY"):
        if k in env:
            a, b = d.register[i] + env[k][0], d.register[i] + env[k][1]
            if a < -T[i] - 1e-6 or b > 1e-6:
                out.append({"sev": "error", "line": 0, "msg": f"{k} runs from {a:.1f} to {b:.1f} in machine coordinates, "
                            f"outside the travel ({-T[i]:g} … 0): move {d.code} or the fixture."})
    if "Z" in env and ops:
        L = [cfg.table.holder_gauge + (o.tool.stickout or 2.5 * o.tool.dia) for o in ops]
        a, b = d.register[2] + env["Z"][0] + min(L), d.register[2] + env["Z"][1] + max(L)
        if a < -T[2] - 1e-6 or b > 1e-6:
            out.append({"sev": "warn", "line": 0, "msg": f"Spindle Z would run from {a:.0f} to {b:.0f} in machine "
                        f"coordinates, travel {-T[2]:g} … 0 (with {cfg.table.holder_gauge:g} mm holder gauge length and "
                        f"{cfg.table.fixture_height:g} mm fixture height assumed): check the clamping height."})
    return out


# ---------------- resolved job setup ----------------
@dataclass
class Resolved:
    cfg: JobSetup
    stock: Stock
    datums: dict
    part: Mesh
    machine: object = None

    def datum(self, setup) -> Datum:
        return self.datums[setup.id]

    def update(self, an, setups):
        """Datums again, after setups were added or removed."""
        self.datums = resolve_datums(self.cfg, setups, an, self.stock, self.machine, self.part)
        return self


def milling(setups):
    return [s for s in setups if (s.get("kind") if isinstance(s, dict) else getattr(s, "kind", "milling")) != "edm"]


def resolve(cfg: JobSetup | None, an, machine=None, setups=None, solid=None) -> Resolved:
    cfg = cfg or JobSetup()
    setups = milling(an.result["setups"]) if setups is None else setups
    mesh = part_mesh(an)
    if setups:
        s0 = setups[0]
        sid, ap = (s0["id"], s0["approach"]) if isinstance(s0, dict) else (s0.id, s0.approach)
        R0 = axes_of(cfg.wcs.get(sid, WcsDef()), ap, an)
    else:
        R0 = np.eye(3)
    stock = build_stock(cfg.stock, an, R0, solid, mesh)
    return Resolved(cfg, stock, resolve_datums(cfg, setups, an, stock, machine, mesh), mesh, machine)


def preview(res: Resolved, an) -> dict:
    """What the Setup panel and the 3D view show."""
    m = res.stock.mesh
    names = {s["id"]: s for s in an.result["setups"]}
    rows = []
    for sid, d in res.datums.items():
        lo, hi = res.stock.bounds(d.R)
        o = d.origin @ d.R.T
        s = names.get(sid, {})
        rows.append({**d.to_dict(), "id": sid, "name": s.get("name", ""), "tilt_deg": s.get("tilt_deg", 0.0),
                     "approach": s.get("approach"), "stock_lo": (lo - o).round(3).tolist(), "stock_hi": (hi - o).round(3).tolist()})
    mach = res.machine
    return {"config": res.cfg.model_dump(), "stock": {**res.stock.summary(), "pts": m.pts.round(3).ravel().tolist(),
                                                      "tris": m.tris.ravel().tolist()},
            "setups": rows, "machine": {"id": mach.id, "name": mach.name, "axes": mach.axes, "travel": mach.travel}
            if mach else None, "modes": MODES, "codes": WCS_CODES[:14]}


# ---------------- operations that remove the allowance ----------------
def _stock_tool(result, reach: float, contact: float, size: float):
    """Largest sensible end mill: from the master catalogue when loaded, else the largest one already planned."""
    from types import SimpleNamespace

    from . import catalog
    mat = result["material"]
    dmax = 20.0 if size > 60 else 16.0 if size > 35 else 12.0
    if catalog.MASTER:
        from .sizing import Sizer
        M = SimpleNamespace(iso=mat.get("iso"), hardness_hrc=mat.get("hardness_hrc"), subgroup=mat.get("subgroup"),
                            status=mat.get("status"))
        sel = Sizer(M, catalog.MASTER).mill("Peripheral", dmax, contact, reach, purpose="stock removal")
        if sel["status"] == "standard":
            t = {"id": "STOCK", "type": "Roughing end mill", "dia": sel["dia"], "family": sel["family"],
                 "status": "standard", "article": sel["article"], "alternatives": [], "note": sel["note"]}
            t["cutting"] = catalog.cutting(t, t["article"], mat.get("subgroup")) if mat.get("status") == "resolved" else None
            return t, None
    cand = [t for t in result["plan"]["tools"] if "end mill" in (t.get("type") or "").lower() and t.get("dia")
            and "ball" not in t["type"].lower() and t.get("status") != "special"]
    if not cand:
        return None, None
    t = max(cand, key=lambda t: (bool((t.get("cutting") or {}).get("fz")), t["dia"]))
    return t, t["id"]


def add_stock_ops(plan, an, res: Resolved) -> None:
    """Facing and outside-contour roughing for the material the stock has beyond the part. Mutates the plan.

    Facing goes into every setup whose tool side carries allowance and that no contour pass clears; the outline is
    roughed from the first setup; a setup from below is added when only the clamping side would keep its material."""
    from . import camplan as cp
    if res.stock.plain or not res.cfg.stock_ops:
        return
    st, result, m = res.stock, an.result, plan.machine
    mill = [s for s in plan.setups if not all(o.kind == "external" for o in s.operations) or not s.operations]
    if not mill:
        return
    s0 = mill[0]
    f0 = make_frame(s0.approach, result["bbox"])
    plo, phi = f0.local(res.part.pts).min(0), f0.local(res.part.pts).max(0)
    slo, shi = f0.local(st.mesh.pts).min(0), f0.local(st.mesh.pts).max(0)
    height = float(phi[2] - plo[2])
    side = float(max(plo[0] - slo[0], plo[1] - slo[1], shi[0] - phi[0], shi[1] - phi[1]))
    out0 = silhouette(res.part, f0.R)
    extra = silhouette(st.mesh, f0.R).difference(out0.buffer(0.1)).area > 1.0
    below = float(plo[2] - slo[2])
    size = float(min(phi[0] - plo[0], phi[1] - plo[1]))
    tnum = max([o.tool.t for s in plan.setups for o in s.operations] or [0]) + 1
    nums = [int(o.id.split("-")[1]) for s in plan.setups for o in s.operations if o.id.split("-")[-1].isdigit()]
    seq = max(nums or [0])
    known = {o.tool.tool_id: o.tool.t for s in plan.setups for o in s.operations}

    def make(setup, kind, tl, depth, note):
        nonlocal seq
        seq += 1
        oid = f"{setup.id}-{seq:02d}"
        a = tl.get("article") or {}
        ref = cp._tool_ref(known.setdefault(tl["id"], tnum), tl)
        D = ref.dia
        apmx = a.get("apmx") or D
        p = cp.Params(ap=round(min(apmx, 0.5 * D if kind == "stock_face" else 1.0 * D), 2),
                      ae=round((0.6 if kind == "stock_face" else 0.3) * D, 2), depth=round(depth, 3),
                      entry="from outside the stock, feed in" if kind == "stock_face" else
                      "from outside the stock, contour passes inwards")
        has = cp._cut(p, tl, "rough", m, plan.warnings, oid)
        op = cp.Operation(id=oid, setup_id=setup.id, kind=kind, strategy=cp.STRATEGY[kind], feature_ids=[], tool=ref,
                          params=p, regime="rough", needs_data=not has, notes=[note])
        cp.apply_physics(op, m, plan.material, plan.warnings)
        return op

    reach0 = height + 0.5
    face_t, _ = _stock_tool(result, 5.0, 2.0, size)
    cont_t, _ = _stock_tool(result, reach0, min(height, 20.0), size) if extra else (None, None)
    if face_t is None:
        plan.warnings.append("The stock has allowance, but no end mill is planned to remove it: add a facing tool.")
        return
    contour_ok, rest = False, 0.0
    if extra and cont_t is not None:
        reach = cp._tool_ref(0, cont_t).stickout
        depth = min(reach0 if below > 0.6 else height, (reach - 3.0) if reach else reach0)
        op = make(s0, "stock_contour", cont_t, depth, f"Removes the side allowance (up to {side:.1f} mm) round the part "
                  f"outline, {depth:.1f} mm deep.")
        contour_ok = not op.needs_data and depth >= height - 0.05
        rest = max(height - depth, 0.0) if depth < height - 0.05 else 0.0
        if rest:
            plan.warnings.append(f"{op.id}: the cutter reaches {depth:.1f} of {height:.1f} mm; the rest of the outline is "
                                 "cut from the other side.")
        if below < 0.6:
            plan.warnings.append(f"{op.id}: no stock below the part, so nothing is left to clamp on while the outline is cut. "
                                 "Add bottom allowance or a dovetail base.")
        s0.operations.insert(0, op)
    want = -np.asarray(s0.approach, float)
    if (below > 0.05 or rest) and not any(float(np.dot(s.approach, want)) > PARALLEL for s in mill):
        ids = [int("".join(c for c in s.id if c.isdigit()) or 0) for s in plan.setups]
        new = cp.SetupPlan(id=f"OP{max(ids) + 10}", name="Turn over: remove the clamping stock",
                           approach=[float(v) + 0.0 for v in want], tilt_deg=s0.tilt_deg)
        plan.setups.append(new)
        mill.append(new)
        plan.notes.append(f"{new.id} was added to machine off the {max(below, 0):.1f} mm of stock below the part"
                          + (" with the dovetail" if res.cfg.stock.dovetail.on else "") + ".")
    for s in mill:
        fr = make_frame(s.approach, result["bbox"])
        h = st.top_above(fr)
        if rest and float(np.dot(s.approach, want)) > PARALLEL:
            lim = (reach - 3.0) if reach else height
            if rest > lim:
                plan.warnings.append(f"{s.id}: {rest - lim:.1f} mm of the outline cannot be reached from either side: use a "
                                     "longer cutter.")
            s.operations.insert(0, make(s, "stock_contour", cont_t, min(rest + 0.5, height, lim), "Rest of the outline that the "
                                        "first setup could not reach, with 0.5 mm overlap."))
        if h < 0.05:
            continue
        c = float(np.dot(fr.R[2], f0.R[2]))
        if abs(c) < 0.999:                                   # a side: the contour pass from the first setup clears it
            if s.tilt_deg > 0.5 or contour_ok or (extra and cont_t is not None and s is not s0 and not any(
                    o.needs_data for o in s0.operations if o.kind == "stock_contour")):
                continue
        s.operations.insert(0, make(s, "stock_face", face_t, h, f"Faces {h:.1f} mm of raw stock down to the part top."))
    if any(o.needs_data for s in plan.setups for o in s.operations if o.kind in ("stock_face", "stock_contour")):
        plan.warnings.append("Stock removal needs cutting data: until it is entered the raw allowance stays on, and the "
                             "tools of the following operations feed through it.")
