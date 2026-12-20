"""Tool-pass simulation engine: job dict -> toolpaths -> Fanuc NC -> verification -> loads -> page data.
Woven in from the toolpass-simulation skill (millsim.py). Changes against the skill: jobs come in as dicts, errors
raise ToolpassError, warnings are collected on the job, results are returned in memory, and the C kernels run as
Numba (kernels.py). Units mm, mm/min, N, MPa. Origin: pre-drilled hole centre, Z0 = top face, climb milling, M03."""
# ruff: noqa: E701, E702, E703, E741, E401, E731
import os, json, math, re, html, hashlib, tempfile, gc
import numpy as np, shapely, shapely.ops
from shapely.geometry import Polygon, Point, LineString
from shapely.ops import linemerge
from . import nc_reader, fe, kernels
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(tempfile.gettempdir(), 'toolpass_cache'); os.makedirs(CACHE, exist_ok=True)


class ToolpassError(ValueError):
    """The job is outside what the generator covers, or its data do not fit (message says why)."""
clean = lambda t: re.sub(r'\s+', ' ', re.sub(r'[^A-Z0-9 .\-+%]', ' ', str(t).upper().replace('Ø', 'D'))).strip()

# ---------- geometry ----------
def make_profile(p):
    r = p.get('corner_r', 0); k = p['type']
    if k == 'rect': w, h = p['width'] / 2, p['height'] / 2; g = Polygon([(-w, -h), (w, -h), (w, h), (-w, h)])
    elif k == 'polygon':  # regular, across flats; rot in degrees, 0 = flat at +X
        n = p['sides']; R = p['across_flats'] / 2 / math.cos(math.pi / n); a0 = math.radians(p.get('rot', 0)) + math.pi / n
        g = Polygon([(R * math.cos(a0 + 2 * math.pi * i / n), R * math.sin(a0 + 2 * math.pi * i / n)) for i in range(n)])
    elif k == 'circle': return Point(0, 0).buffer(p['d'] / 2, quad_segs=360)
    elif k == 'path':  # sharp vertices [x,y]; arcs as {"to":[x,y],"center":[x,y],"ccw":true}
        pts = []
        for s in p['points']:
            if isinstance(s, dict):
                a, b, c = np.array(pts[-1]), np.array(s['to'], float), np.array(s['center'], float); r0 = np.hypot(*(a - c)); t0 = math.atan2(*(a - c)[::-1]); t1 = math.atan2(*(b - c)[::-1])
                sw = (t1 - t0) % (2 * math.pi) if s.get('ccw', True) else -((t0 - t1) % (2 * math.pi)); m = max(8, int(abs(sw) * r0 / .1))
                pts += [(c[0] + r0 * math.cos(t0 + sw * i / m), c[1] + r0 * math.sin(t0 + sw * i / m)) for i in range(1, m)] + [tuple(b)]
            else: pts.append(tuple(s))
        g = Polygon(pts)
    else: raise ToolpassError('unknown profile type ' + k)
    return g.buffer(-r, quad_segs=64).buffer(r, quad_segs=64) if r else g

class Job:
    def __init__(s, job, base_dir=None):
        s.j = j = json.loads(json.dumps(job)); s.dir = base_dir or os.getcwd(); s.warnings = []; s.quiet = False; s.prof = make_profile(j['profile']); s.rh = j['hole_d'] / 2; s.hole = Point(0, 0).buffer(s.rh, quad_segs=180)
        s.depth = j['depth']; s.zend = -(s.depth + j.get('through', 0)); s.n = j['rpm']; s.vl = j.get('link_feed', 6000); s.acc = j.get('accel', 3.0) * 1000; s.mat = dict(dict(name='', kc11=1700, mc=.25, krc=.45), **j['material'])
        s.lim = dict(dict(stress=1300, rupture=4000, wall_um=70), **j.get('limits', {})); s.tools = j['tools']
        if not s.prof.buffer(1e-6).covers(s.hole): raise ToolpassError('the drilled hole must lie inside the profile')
        if s.prof.convex_hull.area - s.prof.area > .01 * s.prof.area: s.warnings.append('Profile is not convex. Generated links assume convex; check the report closely.')
        for k, t in s.tools.items():
            if t['d'] >= j['hole_d']: raise ToolpassError(f'tool {k}: diameter must be smaller than the drilled hole')
            if t['d'] / 2 > j['profile'].get('corner_r', 99) + 1e-3: s.warnings.append(f'Tool {k}: radius {t["d"]/2} cannot form corner R{j["profile"]["corner_r"]}')
            if t['stickout'] <= -s.zend: s.warnings.append(f'Tool {k}: stickout {t["stickout"]} does not clear depth {-s.zend}')
            if t['flute'] < -s.zend and t.get('neck_d', t['shank']) >= t['d'] - .05 and not t.get('wall_extra'): s.warnings.append(f'Tool {k}: flutes end at {t["flute"]} mm inside a {-s.zend:g} mm pocket and the shank is not necked: a necked tool (or 0.02 mm left on the wall below the flutes) avoids shank rub.')
        x0, y0, x1, y1 = s.prof.bounds; s.dx = max(j.get('grid_dx', .02), max(x1 - x0, y1 - y0) / 1500); s.x0, s.y0 = x0 - 1.5, y0 - 1.5; s.nx, s.ny = int((x1 - x0 + 3) / s.dx) + 1, int((y1 - y0 + 3) / s.dx) + 1; s._g = {}
    def grid(s, R):
        if R not in s._g:
            X, Y = np.meshgrid(s.x0 + (np.arange(s.nx) + .5) * s.dx, s.y0 + (np.arange(s.ny) + .5) * s.dx); h = np.zeros((s.ny, s.nx), np.float32)
            reach = s.prof.buffer(-R, quad_segs=64).buffer(R, quad_segs=64); h[X * X + Y * Y <= s.rh ** 2] = -999; h[~shapely.contains_xy(reach.buffer(-1.25 * s.dx), X, Y)] = -999; s._g[R] = h
        return s._g[R].copy()
    def engage(s, P, R):
        """z-map removal. b0,b1: engaged axial band per 2 deg of cutter angle, v: mm3 per step"""
        h = s.grid(R); N = len(P); b0 = np.zeros((N, 180), np.float32); b1 = b0.copy(); v = np.zeros(N); P = np.ascontiguousarray(P, dtype=float)
        kernels.cut(h, s.nx, s.ny, float(s.x0), float(s.y0), float(s.dx), P, float(R), b0, b1, v, float(-s.depth))
        T = np.zeros((N, 2)); T[1:] = np.diff(P[:, :2], axis=0); ds = np.hypot(*T.T); dead = v < 1.5e-3 * np.maximum(ds, 1e-6) * np.maximum(b1.max(1), .05); U = T / np.maximum(ds, 1e-9)[:, None]; a = (np.arange(180) + .5) * np.pi / 90
        off = ~((U[:, :1] * np.cos(a) + U[:, 1:] * np.sin(a)) > .07); off[dead] = True; b0[off] = 0; b1[off] = 0; return b0, b1, v
    def tool(s, k):
        t = s.tools[k]; key = hashlib.md5(json.dumps([t[q] if q in t else None for q in ('d', 'z', 'helix', 'core', 'flute', 'neck_d', 'neck_len', 'shank', 'stickout')]).encode()).hexdigest()[:12]; fn = os.path.join(CACHE, 'cal_' + key + '.json')
        if not os.path.exists(fn): T = s.femodel(k); json.dump(calibrate(T, t), open(fn, 'w')); del T; gc.collect()
        return dict(json.load(open(fn)), R=t['d'] / 2, Z=t['z'], hel=t['helix'], Lc=float(t['stickout']))
    def femodel(s, k):
        t = s.tools[k]; L = t['stickout']; nz = min(68, int(round(L / .5))); ro = t['d'] / 2; nt = 60 if 60 % t['z'] == 0 else 12 * t['z']
        return fe.Tool(t['d'] / 2, t['z'], t['helix'], t.get('core', .62 if t['z'] <= 4 else .70), t['flute'], ro, t.get('neck_d', t['shank']), t.get('neck_len', L), t['shank'], L, nt=nt, dz=L / nz)

def calibrate(T, t):
    zs = np.array([.08, .5, 1, 1.5, 2]) * t['d']; zs = zs[zs < T.L * .6]; c = []; b = []; w = T.z[1]
    for z in zs:
        m = []; cc = []
        for fx, fy in ((1, 0), (0, 1), (.707, .707)): u = T.solve(T.load(max(0, z - w), z + w, Fx=fx, Fy=fy)); cc.append(math.hypot(*u[0].mean(0)[:2])); v = T.vm(u); v[-3:] = 0; m.append(v.max())
        c.append(np.mean(cc)); b.append(max(m))
    v = T.vm(T.solve(T.load(0, t['d'], Tq=1.))); v[-3:] = 0
    return dict(cz=np.polyfit(zs, c, 2)[::-1].tolist(), ks=np.polyfit(zs, b, 2)[::-1].tolist(), kt=float(v.max() / math.sqrt(3)))

# ---------- toolpaths ----------
ring = lambda p: np.array(shapely.geometry.polygon.orient(p, 1).exterior.coords)
sweepang = lambda c: np.sum(c[:-1, 0] * c[1:, 1] - c[1:, 0] * c[:-1, 1])
def dens(c, ds=.04):
    o = [c[0]]
    for a, b in zip(c[:-1], c[1:]): n = max(1, int(math.ceil(np.hypot(*(b - a)) / ds))); o += [a + (b - a) * (i + 1) / n for i in range(n)]
    return np.array(o)
def bez(a, b, ds=.04, bulge=.5):
    m = (a + b) / 2; r = np.hypot(*m); c = m * (1 - min(bulge * 2, r * .6) / max(r, 1e-6)); t = np.linspace(0, 1, max(3, int(np.hypot(*(b - a)) / ds) + 4))[:, None]; return (1 - t) ** 2 * a + 2 * t * (1 - t) * c + t * t * b
def wall(J, R, extra=0.):
    """closed CCW tool-centre contour starting mid-way along its longest straight; returns contour, tangent, inward normal"""
    E = J.prof.buffer(-(R + extra), quad_segs=64)
    if E.is_empty or E.geom_type != 'Polygon': raise ToolpassError('tool does not fit the profile')
    c = ring(E); q = np.array(LineString(c).simplify(.0015).coords); L = np.hypot(*np.diff(q, axis=0).T); mid = (q[:-1] + q[1:]) / 2; i = int(np.argmax(np.where(L > .95 * L.max(), mid[:, 0] + 1e-3 * mid[:, 1], -1e9))); p = (q[i] + q[i + 1]) / 2; ln = LineString(c); s0 = ln.project(Point(p))
    c = np.r_[np.array(shapely.ops.substring(ln, s0, ln.length).coords), np.array(shapely.ops.substring(ln, 0, s0).coords)[1:]]; t = (q[i + 1] - q[i]) / L[i]; return c, t, np.array([-t[1], t[0]])
def level(J, R, ae, allow, extra):
    """[(kind, polyline)] 0 link, 1 rough, 2 wall. Cleared disc grows by ae per pass; once passes break up, each corner is peeled on its own."""
    Er = J.prof.buffer(-allow, quad_segs=64).buffer(-R, quad_segs=64); prev = J.hole; A = []; B = []; k = 0; corner = False; rmax = np.hypot(*ring(J.prof).T).max()
    while J.rh + ae * k < rmax + ae:
        k += 1; E = Er.intersection(Point(0, 0).buffer(J.rh + ae * k - R, quad_segs=360)); S = E.buffer(R, quad_segs=64); left = S.difference(prev.buffer(.004)); segs = []
        if left.area > 1e-3:
            cs = LineString(ring(E)).intersection(left.buffer(R - .03, quad_segs=48)); cs = linemerge(cs) if cs.geom_type != 'LineString' else cs
            for g in ([cs] if cs.geom_type == 'LineString' else [g for g in getattr(cs, 'geoms', []) if g.geom_type == 'LineString']):
                if g.length < .02: continue
                c = np.array(g.coords); c = c[::-1] if sweepang(c) < 0 else c; m = g.interpolate(.5, normalized=True); segs.append((k, math.degrees(math.atan2(m.y, m.x)) % 360, c, g.length))
        if segs and len(segs) > 1 and max(g[3] for g in segs) < 3 * R: corner = True
        (B if corner else A).extend(segs); prev = prev.union(S)
    out = []; order = [g[2] for g in sorted(A, key=lambda g: g[:2])]; groups = []
    for g in B:
        d = [abs((g[1] - h[0] + 180) % 360 - 180) for h in groups]
        if d and min(d) < 22: groups[int(np.argmin(d))][1].append(g)
        else: groups.append((g[1], [g]))
    for h in sorted(groups, key=lambda h: h[0]): order += [g[2] for g in sorted(h[1], key=lambda g: g[0])]
    cur = np.zeros(2)
    for c in order: out += [(0, bez(cur, c[0])), (1, c)]; cur = c[-1]
    fin, t, nrm = wall(J, R, extra); r = max(.3, min(1.5, .4 * (J.rh - R) + .3)); e = fin[0]; ci = e + r * nrm; a = np.linspace(0, math.pi / 2, 40)[:, None]
    li = ci - nrm * r * np.sin(a) - t * r * np.cos(a); lo = ci - nrm * r * np.cos(a) + t * r * np.sin(a); return out + [(0, bez(cur, li[0])), (2, li), (2, fin), (2, lo), (0, np.array([lo[-1], [0., 0.]]))]
_FIT = {}
def fit(P, tol):
    """memoised: the same contour is fitted once per level and once per search point (pure in P and tol)"""
    k = (P.shape, hashlib.md5(np.ascontiguousarray(P).tobytes()).digest(), tol)
    if k not in _FIT:
        if len(_FIT) > 4000: _FIT.clear()
        _FIT[k] = _fit(P, tol)
    return _FIT[k]
def _fit(P, tol):
    i = 0; n = len(P); res = []; s = lambda p: p @ p
    def line(i, j): a, b = P[i], P[j]; d = b - a; L = np.hypot(*d); q = P[i:j + 1] - a; return bool(L > 1e-9 and np.abs(q[:, 0] * d[1] - q[:, 1] * d[0]).max() / L <= tol)
    def arc(i, j):
        if j - i < 4: return None
        a, m, b = P[i], P[(i + j) // 2], P[j]; D = 2 * (a[0] * (m[1] - b[1]) + m[0] * (b[1] - a[1]) + b[0] * (a[1] - m[1]))
        if abs(D) < 1e-7: return None
        c = np.array([(s(a) * (m[1] - b[1]) + s(m) * (b[1] - a[1]) + s(b) * (a[1] - m[1])) / D, (s(a) * (b[0] - m[0]) + s(m) * (a[0] - b[0]) + s(b) * (m[0] - a[0])) / D]); r = np.hypot(*(a - c))
        if r > 200 or r < .15: return None
        q = P[i:j + 1] - c
        if np.abs(np.hypot(*q.T) - r).max() > tol: return None
        an = np.unwrap(np.arctan2(q[:, 1], q[:, 0])); dd = np.diff(an)
        return None if abs(an[-1] - an[0]) > 3. or not ((dd >= -1e-9).all() or (dd <= 1e-9).all()) else (c, an[-1] > an[0])
    def far(f):
        lo, good = i, None
        for j in range(i + 1, n):
            r = f(i, j)
            if r is None or r is False:
                if f is arc and j - i < 8: continue
                break
            lo, good = j, r
        return lo, good
    while i < n - 1:
        jl, _ = far(line); ja, g = far(arc)
        if ja > jl + 2: res.append(('A', ja, g[0], bool(g[1]))); i = ja
        else: i = max(jl, i + 1); res.append(('L', i))
    return res

# ---------- Fanuc post ----------
def f3(v): s = re.sub(r'0+$', '', f'{v:.3f}'); return '0.' if s in ('-0.', '0.') else s
class Post:
    def __init__(s, J, tk, num, title, warn):
        t = J.tools[tk]; j = J.j; s.L = []; s.F = None
        for x in ['%', f'O{num:04d} ({clean(title)[:70]})', '(' + f'{clean(J.mat["name"])}  {clean(j["title"])}'[:76] + ')', '(' + f'T{j.get("tool_no",1):02d} {clean(t["label"])} {clean(t.get("article",""))}  STICKOUT {t["stickout"]:g} MM'[:76] + ')',
                  f'(G54 X0 Y0 AT D{j["hole_d"]:g} HOLE CENTRE)', '(G54 Z0 AT MACHINED TOP FACE  HOLE ALREADY DRILLED)', '(TOOL CENTRE PATH  NO G41 G42  D OFFSET NOT USED)'] + (['(WARNING  HIGH BREAKAGE RISK IN SIMULATION)', 'M00'] if warn else []) + \
                 ['G21 G17 G40 G49 G80 G90 G94 G64', 'G91 G28 Z0.', f'T{j.get("tool_no",1):02d} M06', 'G90 G54 G00 X0. Y0.', f'S{J.n:d} M03', f'G43 H{j.get("tool_no",1):02d} Z50. M08', 'G00 Z5.']: s.L.append(x)
        s.x = s.y = 0.; s.z = 5.; s.g = 'G00'
    def mv(s, x, y, z, F, arc=None, c=None):
        X, Y = round(float(x), 3), round(float(y), 3); Z = None if z is None else round(float(z), 3); t = ''
        if X == s.x and Y == s.y and (Z is None or Z == s.z): return
        g = 'G01' if arc is None else ('G03' if arc else 'G02')
        if g != s.g: t += g + ' '
        if arc is not None or X != s.x: t += f'X{f3(X)} '
        if arc is not None or Y != s.y: t += f'Y{f3(Y)} '
        if Z is not None and Z != s.z: t += f'Z{f3(Z)} '
        if arc is not None:  # recentre on rounded end points so start and end radius agree
            a = np.array([s.x, s.y]); b = np.array([X, Y]); m = (a + b) / 2; d = b - a; n = np.array([-d[1], d[0]]) / np.hypot(*d); c = m + n * ((np.array(c) - m) @ n); t += f'I{f3(c[0]-a[0])} J{f3(c[1]-a[1])} '
        if F != s.F: t += f'F{F:.0f}. '
        s.L.append(t.strip()); s.x, s.y = X, Y; s.z = s.z if Z is None else Z; s.g = g; s.F = F
    def emit(s, P, F, tol):
        for q in fit(P, tol):
            e = P[q[1]]; tiny = np.hypot(e[0] - s.x, e[1] - s.y) < .03
            s.mv(e[0], e[1], None, F) if q[0] == 'L' or tiny else s.mv(e[0], e[1], None, F, q[3], q[2])
    def text(s): return '\n'.join(s.L + ['G00 Z50. M09', 'M05', 'G91 G28 Z0.', 'G90 G49', 'M30', '%']) + '\n'
def zlevels(J, st): l = st['levels']; return [-abs(z) for z in l] if isinstance(l, list) else [round(J.zend * (i + 1) / l, 3) for i in range(l)]
def program(J, sk, tk, warn=False):
    st = J.j['strategies'][sk]; t = J.tools[tk]; R = t['d'] / 2
    if 'nc_text' in st: return st['nc_text'].replace('\r', '')
    if 'nc_file' in st: return open(os.path.join(J.dir, st['nc_file'].replace('{tool}', tk))).read().replace('\r', '')
    vf = round(J.n * t['z'] * st['fz']); p = Post(J, tk, st.get('prog', 1000) + t['z'], f'{st["label"]} {t["label"]}', warn); ex = lambda z: t.get('wall_extra', 0.) if -z > t['flute'] else 0.
    if st['type'] == 'helical':
        pt = st['pitch']; N = math.ceil((-J.zend + .2) / pt - 1e-9); z = round(N * pt + J.zend, 4); p.mv(0, 0, z, 2000); st_max = max(Point(q).distance(J.hole) for q in ring(J.prof))
        if st_max > 2 * R and not getattr(J, 'quiet', False): J.warnings.append(f'{sk}: stock {st_max:.1f} mm is wider than the cutter, one helical contour may leave material (see the wall check)')
        p.mv(*wall(J, R, ex(z))[0][0], None, vf)
        for k in range(N + 1):
            z1 = max(z - pt, J.zend) if k < N else J.zend; c = dens(wall(J, R, ex(z1))[0]); s = np.r_[0, np.cumsum(np.hypot(*np.diff(c, axis=0).T))]; s /= s[-1]
            if k == N: p.L.append('(FINAL FLAT TURN)')
            for q in fit(c, .0015): e = c[q[1]]; zz = z + (z1 - z) * s[q[1]]; p.mv(*e, zz, vf) if q[0] == 'L' else p.mv(*e, zz, vf, q[3], q[2])
            z = z1
        p.mv(0, 0, None, vf); return p.text()
    cf = st.get('corner_feed') or {}; slow = round(vf * cf.get('factor', .4)); cache = {}; zs = zlevels(J, st); zp = 0
    for n, z in enumerate(zs):
        e = ex(z)
        if e not in cache:  # feed per point: slow in heavy engagement and wherever a link touches stock
            lk = (R, st['ae'], st.get('wall_stock', .25), e); J.__dict__.setdefault('_lv', {})  # pure in these: cached across the search
            if lk not in J._lv: J._lv[lk] = [(k, dens(c) if k else c) for k, c in level(J, R, *lk[1:])]
            L = J._lv[lk]; P = np.concatenate([c for _, c in L]); Q = np.c_[P, np.full(len(P), -min(J.depth, abs(zs[0])))]; b0, b1, v = J.engage(Q, R); arc = (b1 > 0).sum(1) * 2
            s = np.r_[0, np.cumsum(np.hypot(*np.diff(P, axis=0).T))]; mk = []
            for hot, w in ((arc > cf.get('arc', 999), .35), (v > 1e-3, .25)):
                M = np.zeros(len(P), bool)
                for i in np.nonzero(hot)[0]: M[np.searchsorted(s, s[i] - w):np.searchsorted(s, s[i] + w) + 1] = 1
                mk.append(M)
            i = 0; cache[e] = []
            for k, c in L: j = i + len(c); cache[e].append((k, c, np.where(mk[0][i:j], slow, vf) if k else np.where(mk[1][i:j], slow, J.vl))); i = j
        p.L.append(f'N{(n+1)*100} (LEVEL {n+1} OF {len(zs)}  Z{z:.1f})'); p.mv(0, 0, z, 2000); last = None
        for k, c, F in cache[e]:
            if k == 2 and last != 2: p.L.append('(WALL PASS)')
            last = k; i = 0
            while i < len(c) - 1:
                j = i + 1
                while j < len(c) - 1 and F[j + 1] == F[i + 1]: j += 1
                p.emit(c[i:j + 1], F[i + 1], .0015 if k else .01); i = j
    p.mv(0, 0, None, J.vl); return p.text()

# ---------- simulate and verify from the program text ----------
def simulate(J, text, sk, tk):
    st = J.j['strategies'].get(sk, {}); tl = J.tool(tk); R = tl['R']; pts, bad, mm = nc_reader.run(text); P = pts[:, :3].copy(); b0, b1, v = J.engage(P, R); N = len(P)
    D = np.diff(P, axis=0); L = np.maximum(np.linalg.norm(D, axis=1), 1e-9); U = D / L[:, None]; vm = pts[1:, 3] / 60; sh = np.sqrt(np.clip((1 + np.sum(U[1:] * U[:-1], axis=1)) / 2, 0, 1)); a = J.acc
    vj = np.sqrt(a * .02 * sh / np.maximum(1 - sh, 1e-9)); ve = np.ascontiguousarray(np.r_[0, np.minimum(vj, np.minimum(vm[1:], vm[:-1])), 0]); kernels.passes(ve, np.ascontiguousarray(L, dtype=float), float(a))
    vp = np.minimum(vm, np.sqrt((2 * a * L + ve[:-1] ** 2 + ve[1:] ** 2) / 2)); dt = np.r_[0, (vp - ve[:-1]) / a + (vp - ve[1:]) / a + np.maximum(0, L - (2 * vp ** 2 - ve[:-1] ** 2 - ve[1:] ** 2) / (2 * a)) / vp]; va = np.r_[0, L / dt[1:] * 60]
    T = np.zeros((N, 2)); T[1:] = D[:, :2]; T /= np.maximum(np.hypot(*T.T), 1e-9)[:, None]; T = np.ascontiguousarray(T); fz = np.ascontiguousarray(va / (J.n * tl['Z'])); o = np.zeros((N, 12)); cz, ks = np.array(tl['cz']), np.array(tl['ks']); m = J.mat
    kernels.force(b0, b1, T, fz, float(R), int(tl['Z']), math.radians(tl['hel']), float(m['kc11']), float(m['mc']), float(m['krc']), float(tl['Lc']), np.ascontiguousarray(cz, float), np.ascontiguousarray(ks, float), float(tl['kt']), o)
    E = J.prof.buffer(-R, quad_segs=64); ins = P[:, 2] < .5; over = float(shapely.distance(shapely.points(P[ins, :2]), E).max()); reach = E.buffer(R, quad_segs=64); ex = J.tools[tk].get('wall_extra', 0.); rep = []; dev = 0; gouge = 0
    lev = zlevels(J, st) if st.get('type') == 'dynamic' else [J.zend * q for q in (.25, .5, .75, 1)]
    for z in {max(q, -J.depth) + .05 for q in lev}:
        q = P[P[:, 2] <= z]; sw = J.hole
        if len(q) > 1: sw = shapely.union_all([LineString(q[i:i + 400, :2]).buffer(R, quad_segs=32) for i in range(0, len(q) - 1, 399) if len(q[i:i + 400]) > 1]).union(sw)
        lf = reach.difference(sw.buffer(ex + .012)); dev = max(dev, lf.area); gouge = max(gouge, sw.difference(J.prof.buffer(.005)).area)
    rap = float(v[pts[:, 4] == 1].sum()); lnk = float(v[(pts[:, 3] >= J.vl) & (pts[:, 4] == 0)].sum()) if st.get('type') == 'dynamic' else 0.; zmin = float(P[:, 2].min())
    chk = [('program format', not bad, str(bad[:3]) if bad else 'ok'), ('arc radius agreement', mm <= .002, f'{mm:.4f} mm'), ('no overcut', over <= .003 and gouge < .02, f'{over:.4f} mm, {gouge:.3f} mm2'), ('nothing left on the wall', dev < .05, f'{dev:.3f} mm2'),
           ('no rapid in material', rap < .01, f'{rap:.2f} mm3'), ('no link at full feed in material', lnk < .05, f'{lnk:.2f} mm3'), ('final depth', abs(zmin - J.zend) < 1e-3, f'{zmin:.3f}')]
    if st.get('type') == 'dynamic' and 'nc_file' not in st: zz = [float(q) for q in re.findall(r'^(?:G01 )?Z(-[\d.]+) F2000', text, re.M)]; chk.append(('level depths', np.allclose(zz, zlevels(J, st)), str(zz)))
    cut = v > 2e-3; on = np.nonzero(P[:, 2] <= 5.001)[0]; a0, a1 = on[0], on[-1]; tc = np.cumsum(dt); near = shapely.distance(shapely.boundary(E), shapely.points(P[:, :2])) < .03; fin = cut & near if (cut & near).any() else cut
    W = np.array([(dt * J.n / 60 * R * np.radians(((b1 > q) & (b0 <= q)).sum(1) * 2)).sum() for q in np.arange(.25, max(1, b1.max()), .5)]) / 1000; i = int(o[:, 11].argmax())
    res = dict(t=tc[a1] - tc[a0], tcut=dt[cut].sum(), Fpk=o[:, 0].max(), F50=np.median(o[cut, 0]), vm=o[:, 11].max(), tip=o[:, 6].max() * 1000, wall=np.percentile(o[fin, 6], 95) * 1000, arcmax=((b1 > 0).sum(1) * 2).max(), hmax=o[:, 4].max(), torque=o[:, 3].max() / 1000, power=(o[:, 2] * 2 * math.pi * J.n / 60 / 1e6).max(), slide=W.max(), vol=v.sum())
    return dict(P=P, pts=pts, dt=dt, va=va, o=o, v=v, arc=(b1 > 0).sum(1) * 2, checks=chk, res={k: float(x) for k, x in res.items()}, peak=dict(Fx=o[i, 7], Fy=o[i, 8], zc=o[i, 9], Tq=o[i, 3]), a0=a0, a1=a1)

# ---------- outputs ----------
def export(r):
    P = r['P']; st = max(1, (r['a1'] - r['a0']) // 2800); ix = np.arange(r['a0'], r['a1'] + 1, st); ix = np.r_[ix, r['a1']] if ix[-1] != r['a1'] else ix; mx = lambda a, s=1: [int(round(float(np.max(a[i:i + st])) * s)) for i in ix]; t = np.cumsum(r['dt']); um = lambda a: (a * 1000).round().astype(int).tolist()
    return dict(res={k: round(x, 3) for k, x in r['res'].items()}, x=um(P[ix, 0]), y=um(P[ix, 1]), z=um(P[ix, 2]), k=[int((r['v'][i:i + st] > 2e-3).any()) for i in ix], l=r['pts'][ix, 5].astype(int).tolist(), t=um(t[ix] - t[r['a0']]), F=mx(r['o'][:, 0]), vm=mx(r['o'][:, 11]), d=mx(r['o'][:, 6], 1000), a=mx(r['arc']), v=r['va'][ix].round().astype(int).tolist())
def part_mesh(J):
    """part body with a rectangular window around the pocket; the live stock fills that window in the page"""
    x0, y0, x1, y1 = J.prof.bounds; w = [x0 - 2.5, x1 + 2.5, y0 - 2.5, y1 + 2.5]; p = J.j.get('part', {}); w = p.get('window', w)
    if 'stl' in p:
        raw = open(os.path.join(J.dir, p['stl']), 'rb').read(); n = int.from_bytes(raw[80:84], 'little')
        if len(raw) == 84 + 50 * n: T = np.frombuffer(raw[84:], np.dtype([('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')]))['v'].astype(float)
        else: T = np.array(re.findall(r'vertex\s+(\S+)\s+(\S+)\s+(\S+)', raw.decode()), float).reshape(-1, 3, 3)
        keep = [t for t in T if not any((np.abs(t[:, a] - q) < 2e-3).all() and t[:, 1 - a].min() > lo - .01 and t[:, 1 - a].max() < hi + .01 for a, q, lo, hi in ((0, w[0], w[2], w[3]), (0, w[1], w[2], w[3]), (1, w[2], w[0], w[1]), (1, w[3], w[0], w[1])))]; T = np.array(keep)
        v, t = np.unique(T.reshape(-1, 3).round(3), axis=0, return_inverse=True); return w, v.reshape(-1).tolist(), t.reshape(-1).tolist()
    b = p.get('block', [w[0] - 4, w[1] + 4, w[2] - 4, w[3] + 4]); H = -p.get('height', J.depth + (0 if J.j.get('through', 0) else 6)); ci = lambda q: [(q[1], q[2]), (q[1], q[3]), (q[0], q[3]), (q[0], q[2])]; V = []; T = []
    for q, z in ((b, 0), (w, 0), (b, H), (w, -J.depth), (b, H)): V += [c for x, y in ci(q) for c in (x, y, z)]
    for i in range(4):
        n = (i + 1) % 4; T += [i, n, 4 + i, n, 4 + n, 4 + i, i, 8 + i, n, n, 8 + i, 8 + n]
        if H == -J.depth: T += [8 + i, 12 + i, 8 + n, 8 + n, 12 + i, 12 + n]
    if H != -J.depth: T += [16, 18, 17, 16, 19, 18]
    return w, [round(float(c), 3) for c in V], T
def params(J, sk, tk, cases, fem):
    st = J.j['strategies'][sk]; t = J.tools[tk]; r = cases[f'{sk}_{tk}']['res']; m = fem[f'{sk}_{tk}']['max']; vf = round(J.n * t['z'] * st.get('fz', 0)); ok = m <= J.lim['stress'] and r['wall'] <= J.lim['wall_um']
    rows = [['Cutter', t.get('article') or t['label'], f"{t['label']}, {t['z']} flutes, {t['stickout']:g} mm overhang"], ['Spindle speed', f'{J.n} rpm', f"Vc {math.pi*t['d']*J.n/1000:.0f} m/min"]]
    if 'fz' in st: rows += [['Feed per tooth', f"{st['fz']:g} mm", 'Programmed at the tool centre'], ['Table feed', f'{vf} mm/min', 'Straight walls and roughing arcs' if st.get('type') == 'dynamic' else 'Constant through the ramp']]
    if st.get('type') == 'helical': rows += [['Helix pitch', f"{st['pitch']:g} mm", 'Depth per turn, climb milling']]
    if st.get('type') == 'dynamic':
        z = zlevels(J, st); c = st.get('corner_feed')
        if c: rows += [['Corner feed', f"{round(vf*c.get('factor',.4))} mm/min", f"Where engagement exceeds {c['arc']}°"]]
        e = t.get('wall_extra', 0) if -z[-1] > t['flute'] else 0; rows += [['Axial depth, ap', f"{max(-np.diff([0]+z)):.1f} mm", f"{len(z)} level{'s' if len(z)>1 else ''}: Z " + ', '.join(f'{q:g}'.replace('-', '−') for q in z)], ['Radial step, ae', f"{st['ae']:g} mm", 'Trochoidal roughing, climb milling'], ['Wall pass', f"{st.get('wall_stock',.25):g} mm", 'One contour at each level' + (f', {e:g} mm left below the flutes' if e else '')], ['Link feed', f'{J.vl} mm/min', 'Clear of the wall']]
    rows += [['Peak load', f"{r['Fpk']:.0f} N, {m} MPa", f"{'Within' if ok else 'ABOVE'} the limits of {J.lim['stress']} MPa and {J.lim['wall_um']} µm, wall deflection {r['wall']:.0f} µm"]]; return rows
def build(J, progress=None):
    """All strategies × tools: program, simulate from the program text, verify, FE stress at the peak load.
    Returns {data (page JSON), nc {case: text}, files {case: O####.NC}, report [..], fails}. Nothing is written."""
    say = progress or (lambda msg, frac=None: None); j = J.j; cases = {}; nc = {}; files = {}; peaks = {}; fails = 0; report = []
    todo = [(sk, tk) for sk, st in j['strategies'].items() for tk in st.get('tools', list(J.tools))]
    for n, (sk, tk) in enumerate(todo):
        st = j['strategies'][sk]; k = f'{sk}_{tk}'; say(f'Simulating {st["label"]} with {J.tools[tk]["label"]}', .5 + .35 * n / len(todo))
        tx = program(J, sk, tk); r = simulate(J, tx, sk, tk); risk = r['res']['vm'] > .6 * J.lim['rupture']
        if risk and 'nc_file' not in st and 'nc_text' not in st: tx = program(J, sk, tk, True); r = simulate(J, tx, sk, tk)
        bad = [c for c in r['checks'] if not c[1]]; fails += len(bad); cases[k] = dict(export(r), risk=bool(risk)); nc[k] = tx; peaks[k] = r['peak']; q = r['res']; files[k] = re.search(r'O(\d{4})', tx)[0] + '.NC'
        line = f"{k}: {q['t']:.1f} s, F {q['Fpk']:.0f} N, vM {q['vm']:.0f} MPa, wall {q['wall']:.0f} um, arc {q['arcmax']:.0f} deg, removed {q['vol']:.0f} mm3, {tx.count(chr(10))} blocks, " + ('VERIFIED' if not bad else 'FAILED ' + '; '.join(f'{c[0]} ({c[2]})' for c in bad))
        report.append(dict(case=k, summary=line, checks=[[c[0], bool(c[1]), c[2]] for c in r['checks']], res=q, risk=bool(risk), verified=not bad))
    tool = {}; fem = {}; say('Finite-element stress at the peak load', .88)
    for tk, t in J.tools.items():
        T = J.femodel(tk); s = slice(1 + (T.nr - 1) * T.nt, 1 + T.nr * T.nt); tool[tk] = dict(nz=T.nz + 1, nt=T.nt, dz=float(T.z[1]), R=t['d'] / 2, shank=t['shank'], L=t['stickout'], flute=t['flute'], label=t['label'], X=(T.X[:, s] * 1000).round().astype(int).reshape(-1).tolist())
        for k, p in peaks.items():
            if k.split('_', 1)[1] != tk: continue
            z = max(p['zc'], .5); u = T.solve(T.load(0, 2 * z, Fx=p['Fx'], Fy=p['Fy'], Tq=p['Tq'])); v = T.vm(u); w = v.copy(); w[-3:] = 0; fem[k] = dict(u=(u[:, s] * 1e4).round().astype(int).reshape(-1).tolist(), s=np.round(v[:, s]).astype(int).reshape(-1).tolist(), max=round(float(w.max())), tip=round(float(np.linalg.norm(u[0].mean(0)[:2]) * 1000)))
            q = cases[k]['res']['vm']
            if abs(fem[k]['max'] - q) >= .15 * q: J.warnings.append(f'{k}: finite-element stress {fem[k]["max"]} MPa differs from the load model ({q:.0f} MPa) by over 15 %')
        del T; gc.collect()
    rs, rt = j['recommended']; rk = f'{rs}_{rt}'; bl = j.get('baseline'); bk = '_'.join(bl) if bl else None; w, V, Tm = part_mesh(J); s = j['strategies']; rr = cases[rk]['res']
    meta = dict(title=j['title'], sub=j.get('subtitle') or f"{rr['t']:.1f} s per pocket" + (f", against {cases[bk]['res']['t']:.1f} s for {s[bl[0]]['label'].lower()}." if bk else '.'), left=j.get('header', 'CERATIZIT India, Standard Solid Carbide'), right=j.get('classification', 'Internal. Limited external distribution.'),
                footer=j.get('footer', '© CERATIZIT \\ 2026. Simulation estimate for trial planning, not validated cutting data.'), strat={k: x['label'] for k, x in s.items()}, cap={k: x.get('caption', x['label']) for k, x in s.items()}, rec=[rs, rt], limit=J.lim['stress'], rh=J.rh, depth=J.depth, window=w, params=params(J, rs, rt, cases, fem), base=([s[bl[0]]['label'] + ', ' + J.tools[bl[1]]['label'], cases[bk]['res']['t']] if bk else None),
                note=j.get('note', f"Simulated values for {J.mat['name']}, no field trial yet. Cut time excludes tool change."), intro=j.get('intro', f"{s[rs]['label']}, {J.mat['name']}, {J.depth:g} mm deep from the Ø{j['hole_d']:g} hole."), setup=j.get('setup', [f"G54: X0 Y0 at the Ø{j['hole_d']:g} hole centre, Z0 on the machined top face.", f"Tool T{j.get('tool_no',1):02d} with length offset H{j.get('tool_no',1):02d}. The path is the tool centre, so no D offset.", 'Standard G-codes, no macros. Helical programs need helical interpolation (XYZ arcs).']))
    D = dict(meta=meta, cases=cases, nc=nc, fe=fem, tool=tool, outer=dict(v=V, t=Tm), profile=np.round(np.array(J.prof.simplify(.004).exterior.coords), 3).tolist())
    say('Done', 1.0); return dict(data=D, nc=nc, files=files, report=report, fails=fails, warnings=list(dict.fromkeys(J.warnings)))


def render(data, three_src='/vendor/three.min.js', data_url=None, title=None):
    """The skill's page. With data_url the page fetches its data; otherwise the data are inlined (offline file)."""
    tp = open(os.path.join(HERE, 'template.html'), encoding='utf8').read(); t = title or data['meta']['title']
    tp = tp.replace('{{TITLE}}', html.escape(t)).replace('{{SEARCH}}', html.escape(f"Interactive 3D milling simulation with running Fanuc G-code, cut time, load chart and tool deflection: {t}.", True))
    cdn = '<script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>'; assert cdn in tp and '/*BOOT*/' in tp
    if data_url:
        return tp.replace(cdn, f'<script src="{html.escape(three_src, True)}"></script>').replace('/*BOOT*/', "fetch(" + json.dumps(data_url) + ",{credentials:'same-origin'}).then(r=>r.json()).then(start).catch(e=>{$('cap').textContent='The simulation could not load. Reload the page to try again.';console.error(e)})")
    th = open(three_src, encoding='utf8').read().replace('</script', '<\\/script'); js = json.dumps(data, separators=(',', ':'))
    return tp.replace('/*BOOT*/', "try{start(JSON.parse($('simdata').textContent))}catch(e){$('cap').textContent='The 3D simulation could not start. Open this file in an up-to-date Chrome or Edge.';console.error(e)}").replace(cdn, '<script type="application/json" id="simdata">' + js.replace('</', '<\\/') + '</script>\n<script>' + th + '</script>')


def sweep(J, sk, tk, grid=None, progress=None, fz_max=None):
    """Vary levels/pitch, ae, fz and corner factor around a strategy. Rows (ok, time_s, vM, wall_um, edge_m, settings),
    inside the limits and fastest first. fz never goes above fz_max (the catalogue value) when it is given."""
    say = progress or (lambda msg, frac=None: None); J.quiet = True; b = dict(J.j['strategies'][sk]); rows = []; z = zlevels(J, b) if b['type'] == 'dynamic' else []; n = len(z); d = J.tools[tk]['d']
    if grid is None:
        grid = [dict(levels=l, ae=a, fz=f, corner_feed=dict(arc=48, factor=c)) for l in sorted({max(1, n - 1), n, n + 1, n + 2}) for a in (.08 * d, .1 * d) for f in (.8 * b['fz'], b['fz'], 1.2 * b['fz']) for c in (.4, .6)] if n else [dict(pitch=p * b['pitch'], fz=f * b['fz']) for p in (.75, 1, 1.5, 2) for f in (.8, 1, 1.3)]
    if fz_max: grid = [g for g in grid if g.get('fz', 0) <= fz_max * 1.0001]
    for i, g in enumerate(grid):
        try: say(f'Searching cutting data {i + 1}/{len(grid)}', i / max(1, len(grid)))
        except TimeoutError: break
        g = {k: (round(x, 4 if k == 'fz' else 3) if isinstance(x, float) else x) for k, x in g.items()}; J.j['strategies'][sk] = dict(b, **g)
        try: r = simulate(J, program(J, sk, tk), sk, tk)['res']
        except ToolpassError: continue
        rows.append((r['vm'] <= J.lim['stress'] and r['wall'] <= J.lim['wall_um'], r['t'], r['vm'], r['wall'], r['slide'], g))
    J.j['strategies'][sk] = b; J.quiet = False; rows.sort(key=lambda r: (not r[0], r[1])); return rows
