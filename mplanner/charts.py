"""Static charts for the Excel workbook (Matplotlib, Agg backend: no display needed)."""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

BLUE, INK, INK2, GRID = "#257de0", "#191919", "#666666", "#e6e6e6"


def _axes(ax, title, ylabel):
    ax.set_title(title, loc="left", fontsize=11, color=INK, fontweight="bold")
    ax.set_ylabel(ylabel, fontsize=9, color=INK2)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color("#bbbbbb")
    ax.tick_params(colors=INK2, labelsize=8, length=0)


def machine_load_png(cam: dict) -> bytes | None:
    """Spindle load (% of the available power/torque at each op's rpm) and tool deflection (% of its limit)
    per operation, each against its own limit line. None when no operation carries physics."""
    ops = [o for o in cam.get("ops", []) if o.get("physics") and o["physics"].get("power_pct") is not None]
    if not ops:
        return None
    ops = ops[:40]
    ids = [o["id"].split("-", 1)[-1] if len(ops) > 15 else o["id"] for o in ops]
    load = [max(o["physics"].get("power_pct") or 0, o["physics"].get("torque_pct") or 0) for o in ops]
    defl = [100 * (o["physics"].get("deflection_mm") or 0) / o["physics"]["deflection_limit_mm"]
            if o["physics"].get("deflection_limit_mm") else 0 for o in ops]
    w = max(8.0, min(16.0, 0.32 * len(ops) + 4))
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(w, 3.6), dpi=130)
    x = range(len(ops))
    for ax, vals, lim, title, ylab, lab in (
            (a1, load, 70, "Spindle load per operation", "% of available power / torque", "70 % limit"),
            (a2, defl, 100, "Tool deflection per operation", "% of the deflection limit", "limit")):
        _axes(ax, title, ylab)
        ax.bar(x, vals, width=0.62, color=BLUE, edgecolor="white", linewidth=1)
        ax.axhline(lim, color=INK2, linestyle=(0, (4, 3)), linewidth=1.2)
        ax.text(len(ops) - 0.5, lim, f" {lab}", va="bottom", ha="right", fontsize=8, color=INK2)
        ax.set_ylim(0, max(lim * 1.25, max(vals) * 1.15 if vals else 0))
        ax.set_xticks(list(x))
        ax.set_xticklabels(ids, rotation=90 if len(ops) > 8 else 0, fontsize=7)
        top = max(range(len(vals)), key=lambda i: vals[i])
        ax.annotate(f"{vals[top]:.0f} %", (top, vals[top]), textcoords="offset points", xytext=(0, 3),
                    ha="center", fontsize=8, color=INK)
    gen = " · generic machine class – enter nameplate data for exact limits" if cam["machine"].get("generic") else ""
    fig.suptitle(f"{cam['machine']['name']}{gen}", x=0.01, ha="left", fontsize=9, color=INK2)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white")
    plt.close(fig)
    return buf.getvalue()
