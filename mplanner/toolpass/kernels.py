"""Numba ports of the tool-pass simulation's C kernels (eng.c): z-map material removal, mechanistic cutting force
and the look-ahead feed planner. Same algorithms and float widths as the C code, so results agree with it; no
compiler is needed at run time (the Space image and the Windows app have none). Compiled once and cached."""
from __future__ import annotations

import math
import os
import tempfile

os.environ.setdefault("NUMBA_CACHE_DIR", os.path.join(tempfile.gettempdir(), "toolpass_cache", "numba"))

import numpy as np  # noqa: E402
from numba import njit, prange  # noqa: E402

_F = np.float32


@njit(cache=True, fastmath=True)
def cut(h, nx, ny, x0, y0, dx, P, R, b0, b1, vol, bot):
    """z-map cut: h = material height per cell (bot or below = none). Out b0, b1 [N, 180]: engaged axial band
    (tip-relative) per 2° world-angle bin; vol [N]: mm³ removed per step. h is updated in place."""
    BOT = _F(bot)
    rs = R + 0.6 * dx
    m = int(R / dx) + 2
    R2 = R * R
    N = P.shape[0]
    ca = np.empty(180)
    sa = np.empty(180)
    for a in range(180):
        t = (a + 0.5) * math.pi / 90.0
        ca[a] = rs * math.cos(t)
        sa[a] = rs * math.sin(t)
    gone = _F(-99.0)
    eps = _F(1e-4)
    for i in range(N):
        x = P[i, 0]
        y = P[i, 1]
        z = _F(P[i, 2])
        zb = z if z > BOT else BOT
        for a in range(180):
            ix = int(math.floor((x + ca[a] - x0) / dx))
            iy = int(math.floor((y + sa[a] - y0) / dx))
            ix = min(max(ix, 0), nx - 1)
            iy = min(max(iy, 0), ny - 1)
            hh = h[iy, ix]
            if hh > zb + eps:
                b0[i, a] = zb - z
                b1[i, a] = hh - z
            else:
                b0[i, a] = 0
                b1[i, a] = 0
        v = 0.0
        cy = int((y - y0) / dx)
        put = gone if zb <= BOT else zb
        for j in range(max(cy - m, 0), min(cy + m, ny - 1) + 1):
            yy = y0 + (j + 0.5) * dx - y
            q = R2 - yy * yy
            if q <= 0:
                continue
            w = math.sqrt(q)
            ka = max(int(math.ceil((x - w - x0) / dx - 0.5)), 0)
            kb = min(int(math.floor((x + w - x0) / dx - 0.5)), nx - 1)
            row = h[j]
            acc = _F(0.0)
            for k in range(ka, kb + 1):        # branch-free so LLVM vectorises it like the C version
                hk = row[k]
                d = hk - zb
                c = d > 0
                acc += d if c else _F(0.0)
                row[k] = put if c else hk
            v += acc
        vol[i] = v * dx * dx


@njit(cache=True, parallel=True, fastmath=True)
def force(b0, b1, T, fz, R, Z, helix, kc, mc, krc, Lc, cz, ks, kt, out):
    """Mechanistic (Kienzle) force per tooth slice, resolved over 24 rotation steps per tooth pitch.
    T: unit feed direction [N, 2]; cz / ks: tip compliance and bending-stress polynomials from the FE calibration.
    out [N, 12]: Fpk, Mpk (N·mm at Lc), Tq mean (N·mm), Tq pk, hmax, arc (deg), deflection pk (mm), Fx, Fy, zc at Mpk,
    mean resultant F, peak von Mises (MPa)."""
    NR = 24
    tb = math.tan(helix)
    ct = np.empty(180)
    st = np.empty(180)
    for a in range(180):
        t = (a + 0.5) * math.pi / 90.0
        ct[a] = math.cos(t)
        st[a] = math.sin(t)
    N = b0.shape[0]
    for i in prange(N):
        o = out[i]
        for q in range(12):
            o[q] = 0.0
        bm = 0.0
        hm = 0.0
        bz = 99.0
        na = 0
        H = np.zeros(180)
        for a in range(180):
            b = b1[i, a]
            if b > 0:
                c = ct[a] * T[i, 0] + st[a] * T[i, 1]
                if c > 0.07:
                    H[a] = fz[i] * c
                    na += 1
                    if b > bm:
                        bm = b
                    if b0[i, a] < bz:
                        bz = b0[i, a]
                    if H[a] > hm:
                        hm = H[a]
        o[4] = hm
        o[5] = na * 2
        if bm <= 0:
            continue
        ns = int(math.ceil((bm - bz) / 0.4))
        if ns < 4:
            ns = 4
        dz = (bm - bz) / ns
        sT = 0.0
        F90 = np.zeros(180)
        for a in range(180):
            if H[a] > 0:
                F90[a] = kc * (H[a] if H[a] >= 0.002 else 0.002) ** (1 - mc) * dz
        for r in range(NR):
            Bx = By = Fx = Fy = Mx = My = Tq = Dx = Dy = 0.0
            for s in range(ns):
                zt = bz + (s + 0.5) * dz
                lag = zt * tb / R
                cc = cz[0] + cz[1] * zt + cz[2] * zt * zt
                sfx = 0.0
                sfy = 0.0
                for t in range(Z):  # clockwise spindle: world angle decreases
                    an = -(2 * math.pi * r / NR / Z) + 2 * math.pi * t / Z + lag
                    an -= 2 * math.pi * math.floor(an / (2 * math.pi))
                    a = int(an * 90 / math.pi)
                    if a > 179:
                        a = 179
                    if H[a] > 0 and zt < b1[i, a] and zt >= b0[i, a]:
                        Ft = F90[a]
                        Fr = krc * Ft  # force on the tool: against the cutting direction, and inward
                        sfx += -Ft * st[a] - Fr * ct[a]
                        sfy += Ft * ct[a] - Fr * st[a]
                        Tq += Ft * R
                Fx += sfx
                Fy += sfy
                Mx += sfx * (Lc - zt)
                My += sfy * (Lc - zt)
                Dx += sfx * cc
                Dy += sfy * cc
                kk = ks[0] + ks[1] * zt + ks[2] * zt * zt
                Bx += sfx * kk
                By += sfy * kk
            F = math.hypot(Fx, Fy)
            M = math.hypot(Mx, My)
            D = math.hypot(Dx, Dy)
            if F > o[0]:
                o[0] = F
            if M > o[1]:
                o[1] = M
                o[7] = Fx
                o[8] = Fy
                o[9] = Lc - M / F if F > 0 else 0.0
            if D > o[6]:
                o[6] = D
            if Tq > o[3]:
                o[3] = Tq
            vm = math.sqrt(Bx * Bx + By * By + 3 * kt * kt * Tq * Tq)
            if vm > o[11]:
                o[11] = vm
            sT += Tq
            o[10] += F / NR
        o[2] = sT / NR


@njit(cache=True)
def passes(ve, L, acc):
    """Forward/backward pass of the look-ahead planner: limit the junction speeds by the axis acceleration."""
    n = ve.shape[0]
    for i in range(1, n):
        q = math.sqrt(ve[i - 1] * ve[i - 1] + 2 * acc * L[i - 1])
        if q < ve[i]:
            ve[i] = q
    for i in range(n - 2, -1, -1):
        q = math.sqrt(ve[i + 1] * ve[i + 1] + 2 * acc * L[i])
        if q < ve[i]:
            ve[i] = q
