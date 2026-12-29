"""Stock-removal simulation on a height map (2.5D / 3-axis), one map per setup in the setup frame.

The stock is the job's raw stock (jobsetup), less what the earlier setups removed; without a job setup it is the
part's bounding block (top at Z0 in the setup frame). Every move of the setup's programs
lowers the map under the tool shape (flat, bull-nose, ball, drill point). Compared with the part's own
height map (its top-visible surface from the tool side) this gives:

* removed volume per operation and per setup,
* rest stock (what is left above the part),
* gouges (cut below the part surface), attributed to the operation that cut the cell last,
* rapids that run into material,
* radial engagement ae/D for every cut step (used for the chip-load map).

With a job setup the paths are also fitted to the material that is really there: retract planes above the highest
stock, and rapids that would drop into material become feed moves (fit=True).

Limits, stated in every report: undercuts are not modelled (material is assumed below every stock surface, so
results are on the safe side).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .camplan import DRILLING
from .geometry import MESH_DEFLECTION, triangulation

GOUGE_TOL = MESH_DEFLECTION + 0.02      # mm – below this a "gouge" is tessellation noise
RAPID_TOL = 0.1                         # mm of material in the way before a rapid is flagged
MAX_CELLS = 360_000
EDGE_BREAK = {"spot", "chamfer"}


# ---------------- grid and tool ----------------
@dataclass
class Grid:
    x0: float
    y0: float
    cell: float
    nx: int
    ny: int
    z_bottom: float

    def index(self, x, y):
        return int((x - self.x0) // self.cell), int((y - self.y0) // self.cell)

    def centres(self, i0, i1, j0, j1):
        xs = self.x0 + (np.arange(i0, i1) + 0.5) * self.cell
        ys = self.y0 + (np.arange(j0, j1) + 0.5) * self.cell
        return np.meshgrid(xs, ys)

    def meta(self) -> dict:
        return {"x0": self.x0, "y0": self.y0, "cell": self.cell, "nx": self.nx, "ny": self.ny, "z_bottom": self.z_bottom}


@dataclass
class ToolShape:
    R: float
    corner_r: float = 0.0
    kind: str = "endmill"           # endmill | ball | drill
    tip_deg: float = 140.0

    @classmethod
    def of(cls, dia, corner_r=0.0, kind="endmill", tip_deg=140.0):
        R = max(float(dia or 0) / 2, 0.05)
        cr = R if kind == "ball" else min(float(corner_r or 0), R)
        return cls(R, cr, kind, tip_deg)

    @classmethod
    def from_ref(cls, ref):
        t = (ref.type or "").lower() + " " + (ref.description or "").lower()
        if "spot" in t or "centre drill" in t or "center drill" in t:
            return cls.of(ref.dia, 0, "drill", 90.0)
        if "drill" in t and "mill" not in t:
            return cls.of(ref.dia, 0, "drill", 140.0)
        if "ball" in t:
            return cls.of(ref.dia, ref.dia / 2, "ball")
        return cls.of(ref.dia, ref.corner_r or 0.0, "endmill")

    def dz(self, r):
        """Height of the cutting edge above the tool tip at radius r (r ≤ R)."""
        r = np.asarray(r, float)
        if self.kind == "drill":
            return r / math.tan(math.radians(self.tip_deg / 2))
        c = self.corner_r
        if c <= 0:
            return np.zeros_like(r)
        a = self.R - c
        out = np.zeros_like(r)
        m = r > a
        out[m] = c - np.sqrt(np.clip(c * c - (r[m] - a) ** 2, 0, None))
        return out


# ---------------- part height map ----------------
def _corners_local(frame, b):
    c = np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
    return frame.local(c)



def stock_grid(an, frame, cell=None, extra=None) -> Grid:
    """Grid over the part's bounding box; extra: model points (the raw stock) it has to cover as well."""
    b = an.result["bbox"]
    corners = np.array([[x, y, z] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
    loc = frame.local(corners)
    if extra is not None:
        loc = np.vstack([loc, frame.local(extra)])
    lo, hi = loc.min(0), loc.max(0)
    sx, sy = hi[0] - lo[0], hi[1] - lo[1]
    if cell is None:
        cell = max(0.2, min(1.0, math.sqrt(sx * sy / MAX_CELLS)))
    nx, ny = max(2, int(math.ceil(sx / cell))), max(2, int(math.ceil(sy / cell)))
    return Grid(float(lo[0]), float(lo[1]), float(cell), nx, ny, float(lo[2]))


def part_heightfield(an, frame, cell=None, grid=None):
    """(grid, H): top-visible part surface in the setup frame; cells with no part surface = stock bottom."""
    g = grid or stock_grid(an, frame, cell)
    return g, rasterise(((frame.local(p), t) for p, t in (triangulation(f.face) for f in an.faces)
                         if p is not None and len(t)), g)


def rasterise(patches, g: Grid) -> np.ndarray:
    """Highest surface point per grid cell of triangle patches [(points in the setup frame, triangles)]."""
    H = np.full((g.ny, g.nx), -np.inf)
    for P, tris in patches:
        A, B, C = P[tris[:, 0]], P[tris[:, 1]], P[tris[:, 2]]
        n_z = (B[:, 0] - A[:, 0]) * (C[:, 1] - A[:, 1]) - (B[:, 1] - A[:, 1]) * (C[:, 0] - A[:, 0])
        keep = np.abs(n_z) > 1e-9                      # vertical walls add nothing to a height map
        A, B, C, n_z = A[keep], B[keep], C[keep], n_z[keep]
        lo = np.minimum(np.minimum(A, B), C)
        hi = np.maximum(np.maximum(A, B), C)
        i0 = np.clip(np.floor((lo[:, 0] - g.x0) / g.cell - 0.5).astype(int) + 1, 0, g.nx)
        i1 = np.clip(np.floor((hi[:, 0] - g.x0) / g.cell - 0.5).astype(int) + 1, 0, g.nx)
        j0 = np.clip(np.floor((lo[:, 1] - g.y0) / g.cell - 0.5).astype(int) + 1, 0, g.ny)
        j1 = np.clip(np.floor((hi[:, 1] - g.y0) / g.cell - 0.5).astype(int) + 1, 0, g.ny)
        # a triangle with no cell centre inside its box covers no centre; the surface around it is
        # sampled by its neighbours, so it adds nothing
        small = (i1 <= i0) | (j1 <= j0)
        for k in np.nonzero(~small)[0]:
            X, Y = g.centres(i0[k], i1[k], j0[k], j1[k])
            a, b, c = A[k], B[k], C[k]
            w1 = ((b[0] - X) * (c[1] - Y) - (b[1] - Y) * (c[0] - X)) / n_z[k]
            w2 = ((c[0] - X) * (a[1] - Y) - (c[1] - Y) * (a[0] - X)) / n_z[k]
            w3 = 1 - w1 - w2
            m = (w1 >= -1e-9) & (w2 >= -1e-9) & (w3 >= -1e-9)
            if m.any():
                z = w1 * a[2] + w2 * b[2] + w3 * c[2]
                sub = H[j0[k]:j1[k], i0[k]:i1[k]]
                sub[m] = np.maximum(sub[m], z[m])
    H[~np.isfinite(H)] = g.z_bottom
    return np.maximum(H, g.z_bottom)


def carve(h, g: Grid, frame, prior, dz=None):
    """Lower a fresh stock map by what earlier setups removed. prior: [(frame, grid, h)] of those setups.

    A point is gone when it lies above the final height map of any earlier setup. Every column is walked down from
    its top until the first point that is still there, then refined by bisection."""
    if not prior:
        return h
    dz = dz or min(0.25, g.cell)
    X, Y = g.centres(0, g.nx, 0, g.ny)
    X, Y, z = X.ravel(), Y.ravel(), h.ravel().copy()
    idx = np.nonzero(z > g.z_bottom + 1e-6)[0]

    def gone(i, zz):
        M = frame.model(np.c_[X[i], Y[i], zz])
        out = np.zeros(len(i), bool)
        for fr, pg, ph in prior:
            q = fr.local(M)
            a = np.floor((q[:, 0] - pg.x0) / pg.cell).astype(int)
            b = np.floor((q[:, 1] - pg.y0) / pg.cell).astype(int)
            ok = (a >= 0) & (b >= 0) & (a < pg.nx) & (b < pg.ny)
            out[ok] |= q[ok, 2] > ph[b[ok], a[ok]] + 1e-6
        return out
    idx = idx[gone(idx, z[idx] - 2e-3)]
    while len(idx):
        z[idx] = np.maximum(z[idx] - dz, g.z_bottom)
        still = gone(idx, z[idx] - 2e-3) & (z[idx] > g.z_bottom + 1e-6)
        stop = idx[~still]
        stop = stop[z[stop] > g.z_bottom + 1e-6]
        lo, hi = z[stop].copy(), z[stop] + dz                # solid at lo, removed at hi
        for _ in range(6):
            mid = (lo + hi) / 2
            m = gone(stop, mid - 2e-3)
            hi, lo = np.where(m, mid, hi), np.where(m, lo, mid)
        z[stop] = lo
        idx = idx[still]
    return z.reshape(h.shape)


# ---------------- stock ----------------
@dataclass
class Stock:
    grid: Grid
    part: np.ndarray
    h: np.ndarray = None
    owner: np.ndarray = None
    ops: list = field(default_factory=list)
    removed: dict = field(default_factory=dict)
    rapid_hits: list = field(default_factory=list)
    last_pts: np.ndarray = None

    def __post_init__(self):
        if self.h is None:
            self.h = np.zeros((self.grid.ny, self.grid.nx))
        if self.owner is None:
            self.owner = np.full((self.grid.ny, self.grid.nx), -1, np.int16)

    def _op_index(self, op_id):
        if op_id not in self.ops:
            self.ops.append(op_id)
            self.removed[op_id] = 0.0
        return self.ops.index(op_id)

    def _stamp(self, p0, p1, tool: ToolShape, oi: int):
        """Lower the map along one straight move. Returns (cells newly cut with material, max penetration)."""
        g = self.grid
        R = tool.R
        xa, xb = min(p0[0], p1[0]) - R, max(p0[0], p1[0]) + R
        ya, yb = min(p0[1], p1[1]) - R, max(p0[1], p1[1]) + R
        i0, i1 = max(0, int((xa - g.x0) / g.cell)), min(g.nx, int((xb - g.x0) / g.cell) + 1)
        j0, j1 = max(0, int((ya - g.y0) / g.cell)), min(g.ny, int((yb - g.y0) / g.cell) + 1)
        if i1 <= i0 or j1 <= j0:
            return 0, 0.0
        X, Y = g.centres(i0, i1, j0, j1)
        dx, dy, dzs = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        L2 = dx * dx + dy * dy
        if L2 < 1e-12:
            t = np.zeros_like(X)
        else:
            t = np.clip(((X - p0[0]) * dx + (Y - p0[1]) * dy) / L2, 0, 1)
        cx, cy = p0[0] + t * dx, p0[1] + t * dy
        r = np.hypot(X - cx, Y - cy)
        m = r <= R
        if not m.any():
            return 0, 0.0
        z = p0[2] + t * dzs
        if abs(dzs) > 1e-9 and L2 > 1e-12 and tool.kind != "drill" and tool.corner_r <= 0:
            # moving down along the move: the lowest point the cell sees is where the tool leaves it
            half = np.sqrt(np.clip(R * R - ((X - p0[0]) * dy - (Y - p0[1]) * dx) ** 2 / L2, 0, None)) / math.sqrt(L2)
            z = np.minimum(p0[2] + np.clip(t + half, 0, 1) * dzs, p0[2] + np.clip(t - half, 0, 1) * dzs)
        elif L2 <= 1e-12:
            z = np.full_like(X, min(p0[2], p1[2]))
        zc = z + tool.dz(np.minimum(r, R))
        if tool.corner_r > 0 and abs(dzs) > 1e-9 and L2 > 1e-12:
            # shaped tool on a sloped move: the lowest point a cell sees lies anywhere in the window where the
            # tool reaches it; sample the window (5 positions) and keep the lowest valid cut
            half = np.sqrt(np.clip(R * R - ((X - p0[0]) * dy - (Y - p0[1]) * dx) ** 2 / L2, 0, None)) / math.sqrt(L2)
            best = zc
            for k in (-1.0, -0.5, 0.5, 1.0):
                tk = np.clip(t + k * half, 0, 1)
                rk = np.hypot(X - (p0[0] + tk * dx), Y - (p0[1] + tk * dy))
                zk = np.where(rk <= R, p0[2] + tk * dzs + tool.dz(np.minimum(rk, R)), np.inf)
                best = np.minimum(best, zk)
            zc = best
        sub = self.h[j0:j1, i0:i1]
        own = self.owner[j0:j1, i0:i1]
        zc = np.maximum(zc, g.z_bottom)
        cut = m & (sub > zc + 1e-6)
        if not cut.any():
            return 0, 0.0
        pen = float((sub[cut] - zc[cut]).max())
        newly = int(np.count_nonzero(cut & (sub > zc + 0.01)))
        self.removed[self.ops[oi]] += float((sub[cut] - zc[cut]).sum()) * g.cell * g.cell / 1000.0
        sub[cut] = zc[cut]
        own[cut] = oi
        return newly, pen

    def cut(self, pts, tool: ToolShape, op_id: str, rapid=False):
        """Run a polyline; returns ae/D per step (≈1 = full slot, 0 = air). Rapids are checked for material."""
        oi = self._op_index(op_id)
        P = np.asarray(pts, float)
        if len(P) < 2:
            self.last_pts = P
            return np.zeros(0)
        if rapid:
            for a, b in zip(P[:-1], P[1:]):
                _, pen = self._stamp(a, b, tool, oi)
                if pen > RAPID_TOL and len(self.rapid_hits) < 50:
                    self.rapid_hits.append({"op": op_id, "from": np.round(a, 2).tolist(), "to": np.round(b, 2).tolist(),
                                            "depth": round(pen, 2)})
            self.last_pts = P
            return np.zeros(len(P) - 1)
        step = max(self.grid.cell * 2, min(tool.R / 2, 2.0))
        res, eng = [P[0]], []
        for a, b in zip(P[:-1], P[1:]):
            L = float(np.hypot(*(b[:2] - a[:2])))
            n = max(1, int(math.ceil(L / step)))
            for k in range(1, n + 1):
                q = a + (b - a) * (k / n)
                newly, _ = self._stamp(res[-1], q, tool, oi)
                seg = L / n
                eng.append(newly * self.grid.cell ** 2 / (2 * tool.R * seg) if seg > 1e-6 else 0.0)
                res.append(q)
        self.last_pts = np.asarray(res)
        return np.clip(np.asarray(eng), 0, 1.5)

    def drill(self, x, y, zbot, tool: ToolShape, op_id: str):
        oi = self._op_index(op_id)
        self._stamp([x, y, zbot], [x, y, zbot], tool, oi)

    def top_at(self, x, y, R) -> float:
        """Highest material under a tool of radius R standing at x, y."""
        g = self.grid
        i0, i1 = max(0, int((x - R - g.x0) / g.cell)), min(g.nx, int((x + R - g.x0) / g.cell) + 1)
        j0, j1 = max(0, int((y - R - g.y0) / g.cell)), min(g.ny, int((y + R - g.y0) / g.cell) + 1)
        if i1 <= i0 or j1 <= j0:
            return g.z_bottom
        X, Y = g.centres(i0, i1, j0, j1)
        m = np.hypot(X - x, Y - y) <= R
        return float(self.h[j0:j1, i0:i1][m].max()) if m.any() else g.z_bottom


# ---------------- setup simulation ----------------
def _min3(a):
    """Lowest of each cell and its neighbours. Beyond the grid there is nothing, so an edge cell has a low neighbour
    like any other wall cell."""
    p = np.pad(a, 1, mode="constant", constant_values=a.min())
    out = a.copy()
    for dj in (0, 1, 2):
        for di in (0, 1, 2):
            np.minimum(out, p[dj:dj + a.shape[0], di:di + a.shape[1]], out=out)
    return out



def _cluster(cells, depth, owner, ops, g, frame, n=10):
    order = np.argsort(-depth)
    seen, out = set(), []
    for k in order:
        j, i = cells[0][k], cells[1][k]
        key = (int(i * g.cell // 5), int(j * g.cell // 5))
        if key in seen:
            continue
        seen.add(key)
        x, y = g.x0 + (i + 0.5) * g.cell, g.y0 + (j + 0.5) * g.cell
        o = int(owner[j, i])
        out.append({"op": ops[o] if 0 <= o < len(ops) else None, "x": round(float(x), 2), "y": round(float(y), 2),
                    "depth": round(float(depth[k]), 3),
                    "model": np.round(frame.model([x, y, 0.0]), 2).tolist()})
        if len(out) >= n:
            break
    return out


def _fit_rapid(P, st: Stock, R: float, clear0: float, clear: float):
    """One rapid polyline against the stock as it stands: [(kind, points)], lifted to the retract plane, with the
    part of a straight descent that would enter material turned into a feed move. Returns (moves, metres of feed)."""
    P = [list(map(float, p)) for p in P]
    for p in P:
        if p[2] >= clear0 - 1e-6:
            p[2] += clear - clear0
    Q = [P[0]]
    for a, b in zip(P[:-1], P[1:]):                          # traverses that would hit material go over it
        L = float(np.hypot(b[0] - a[0], b[1] - a[1]))
        if L > 1e-6 and min(a[2], b[2]) < clear - 1e-6:
            n = max(2, int(L / max(st.grid.cell, R / 2)) + 1)
            if any(st.top_at(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), R) >
                   a[2] + t * (b[2] - a[2]) + RAPID_TOL for t in np.linspace(0, 1, n)):
                Q += [[a[0], a[1], clear], [b[0], b[1], clear]]
        Q.append(b)
    P = Q
    out, cur, slow = [], [P[0]], 0.0
    for a, b in zip(P[:-1], P[1:]):
        if abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) < 1e-6 and b[2] < a[2] - 1e-9:
            top = st.top_at(b[0], b[1], R)
            if top > b[2] + RAPID_TOL:
                z = min(top + 2.0, a[2])
                if a[2] - z > 1e-6:
                    cur.append([b[0], b[1], z])
                if len(cur) > 1:
                    out.append(("rapid", cur))
                out.append(("plunge", [cur[-1], b]))
                slow += z - b[2]
                cur = [b]
                continue
        cur.append(b)
    if len(cur) > 1:
        out.append(("rapid", cur))
    return out, slow


def simulate_setup(an, plan, setup, paths, cell=None, keep=False, engagement=None, job=None, prior=None, fit=False):
    """Simulate one setup. engagement: optional dict filled with {op_id: [per-move arrays of ae/D]}.

    job: jobsetup.Resolved (raw stock); prior: [(frame, grid, h)] of the setups already run; fit: adapt the paths to
    the material that is there (retract plane, R planes, descents) — changes the paths in place."""
    from .camgeo import make_frame

    frame = make_frame(setup.approach, an.result["bbox"])
    if job is None:
        g, part = part_heightfield(an, frame, cell)
        st = Stock(g, part)
    else:
        g = stock_grid(an, frame, cell, job.stock.mesh.pts)
        _, part = part_heightfield(an, frame, grid=g)
        raw = rasterise([(frame.local(job.stock.mesh.pts), job.stock.mesh.tris)], g)
        # a gouge of an earlier setup is reported there; here (and against map resolution) the part itself is whole
        st = Stock(g, part, h=np.maximum(carve(raw, g, frame, prior), part))
    h0 = st.h.copy()
    kinds = {o.id: o.kind for o in setup.operations}
    for o in setup.operations:
        pa = paths.get(o.id)
        if not pa or not (pa.moves or pa.cycle) or not o.tool.dia:
            continue
        tool = ToolShape.from_ref(o.tool)
        st._op_index(o.id)
        clear0 = o.params.clearance
        clear = max(clear0, float(st.h.max()) + clear0) if fit else clear0
        if fit:
            pa.clear = clear
        if o.kind in DRILLING and pa.cycle:
            rs, dr = [], pa.cycle.get("r") or 2.0
            for x, y, zt, zb in pa.cycle["points"]:
                top, r_plane = st.top_at(x, y, max(tool.R - g.cell / 2, 0.05)), zt + dr
                if top > r_plane + RAPID_TOL:                # the rapid to the R plane would enter material
                    if fit:                                  # start the feed above what is still there
                        r_plane = round(min(top + dr, clear), 3)
                    elif len(st.rapid_hits) < 50:
                        st.rapid_hits.append({"op": o.id, "from": [x, y, clear], "to": [x, y, r_plane],
                                              "depth": round(top - r_plane, 2)})
                rs.append(r_plane)
                st.drill(x, y, zb, tool, o.id)
            if fit:
                pa.cycle["R"] = rs
                if any(r > q[2] + dr + 1e-3 for r, q in zip(rs, pa.cycle["points"])):
                    pa.warnings.append("Material still lies above the hole entry: the feed starts above it (R plane "
                                       "raised). Machine that stock first where you can.")
            continue
        per_move, moves, slow = [], [], 0.0
        for mv in pa.moves:
            todo = [(mv["k"], mv["p"])]
            if fit and mv["k"] == "rapid":
                todo, s = _fit_rapid(mv["p"], st, tool.R, clear0, clear)
                slow += s
            elif fit and clear > clear0:
                todo = [(mv["k"], [[q[0], q[1], q[2] + (clear - clear0 if q[2] >= clear0 - 1e-6 else 0.0)]
                                   for q in mv["p"]])]
            for k, pts in todo:
                e = st.cut(pts, tool, o.id, rapid=(k == "rapid"))
                per_move.append({"k": k, "eng": e, "pts": st.last_pts})
                moves.append({"k": k, "p": [list(map(float, q)) for q in pts]})
        if fit:
            pa.moves = moves
            pa.finish()
            if slow > 0.5:
                pa.warnings.append(f"{slow:.1f} mm of approach runs in feed, because raw stock is still in the way there.")
        if engagement is not None:
            engagement[o.id] = per_move
    rest = st.h - part
    # one cell of lateral tolerance: a wall cell whose centre the tool edge clips by less than a cell is not
    # counted (a height map cannot resolve wall position finer than its cell)
    gouge = _min3(part) - st.h
    # spot drills and chamfer tools break edges on purpose: report those cells apart from gouges
    intended = np.zeros_like(rest, bool)
    for k, op_id in enumerate(st.ops):
        if kinds.get(op_id) in EDGE_BREAK:
            intended |= st.owner == k
    gc = np.nonzero((gouge > GOUGE_TOL) & ~intended)
    ec = np.nonzero((gouge > GOUGE_TOL) & intended)
    rep = {
        "setup": setup.id, "grid": g.meta(),
        "removed_cm3": round(float((h0 - st.h).sum()) * g.cell ** 2 / 1000, 2),
        "ops": {k: {"removed_cm3": round(v, 3)} for k, v in st.removed.items()},
        "rest": {"max_mm": round(float(rest.max()), 2),
                 "over_0_5_pct": round(100.0 * float(np.mean(rest > 0.5)), 1),
                 "volume_cm3": round(float(np.clip(rest, 0, None).sum()) * g.cell ** 2 / 1000, 2)},
        "gouges": {"count": int(len(gc[0])), "area_mm2": round(len(gc[0]) * g.cell ** 2, 2),
                   "max_depth": round(float(gouge[gc].max()), 3) if len(gc[0]) else 0.0,
                   "worst": _cluster(gc, gouge[gc], st.owner, st.ops, g, frame) if len(gc[0]) else []},
        "edge_breaks": {"count": int(len(ec[0])), "area_mm2": round(len(ec[0]) * g.cell ** 2, 2),
                        "max_depth": round(float(gouge[ec].max()), 3) if len(ec[0]) else 0.0},
        "rapid_hits": st.rapid_hits,
        "start": ("raw stock less what the earlier setups removed" if prior else "raw stock") if job is not None
                 else "full block",
        "start_top_mm": round(float(h0.max()), 2),
        "limits": ("Starts from " + (("the raw stock less what the earlier setups removed" if prior else
                                      "the raw stock") if job is not None else "the full block") +
                   "; operations still waiting for cutting data count as cut; undercuts are not modelled; resolution "
                   "%.2f mm (wall errors smaller than one cell are not detected)." % g.cell),
    }
    return (rep, st) if keep else (rep, None)
