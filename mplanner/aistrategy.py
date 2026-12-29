"""AI strategy layer: Claude refines the deterministic machining plan with tool use.

Claude never writes G-code and never invents data. It inspects the part and the plan through
tools (catalogue search, cutting data, field evidence, clearance check, a safe calculator) and
returns a list of changes through `submit_plan`. Every change is validated here:
- articles must exist in the Toolfinder data and match the operation's Ø class,
- Vc must stay inside the catalogue range, fz within ±20 % of the catalogue value,
- ap / ae / stock / entry / coolant / strategy changes must respect the tool and machine.
Rejected changes come back with the reason. The geometry engine and the deterministic verifier
run after the changes; a second Claude pass may review the verifier report.

Prompt caching: tools and system prompt are one fixed prefix, the same in both passes, with a cache breakpoint at its
end. In the tool loop a second breakpoint moves along on the newest message, so every turn reads the earlier turns
from the cache instead of paying for them again.
"""
from __future__ import annotations

import ast
import json
import math
import operator
import os
import time

from . import catalog
from .camplan import DRILLING, MachiningPlan

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
MAX_TURNS = 10
KINDS_SWAP = {"pocket_rough": {"pocket_trochoidal"}, "pocket_trochoidal": {"pocket_rough"},
              "slot": {"slot_trochoidal"}, "slot_trochoidal": {"slot"}, "drill": {"peck_drill"}, "peck_drill": {"drill"}}

SYSTEM = """You are a senior CNC application engineer at CERATIZIT. You review a machining plan that a
rule engine built from a 3D model, and you improve it for cycle time, tool life and process security.
Rules you must follow:
- Use only CERATIZIT tools that search_tools returns, and cutting data that cutting_data returns.
  Never invent article numbers, Vc, fz or tool-life figures. Vc must stay in the catalogue range and fz
  within ±20 % of the catalogue value; give the reason (rigidity, engagement, chip thinning).
- Prefer dynamic (trochoidal) roughing for deep slots and cavities when the tool and machine allow it.
- Keep stepdown (ap) within the tool's ap max, keep ae sensible for the strategy.
- Check clearance before changing stick-out or tool Ø. Use calc for any arithmetic.
- Propose only changes that clearly help; an empty change list is fine.
When you are asked to improve a plan, finish by calling submit_plan exactly once. When you are asked to review
generated programs, call submit_review once instead: flag anything unsafe or wasteful."""

TOOLS = [
    {"name": "get_part", "description": "Part summary: material, machine, setups and features with key dimensions.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_plan", "description": "Current operations (id, setup, kind, tool, Vc, n, fz, vf, ap, ae, stock, entry, needs_data).",
     "input_schema": {"type": "object", "properties": {"setup_id": {"type": "string"}}}},
    {"name": "search_tools", "description": "Search the CERATIZIT Toolfinder catalogue (no prices).",
     "input_schema": {"type": "object", "properties": {
         "kind": {"type": "string", "enum": ["endmill", "drill"]}, "family": {"type": "string"},
         "dia": {"type": "number"}, "min_reach": {"type": "number", "description": "ap max (end mill) or usable length (drill), mm"},
         "flutes": {"type": "integer"}, "limit": {"type": "integer"}}, "required": ["kind"]}},
    {"name": "cutting_data", "description": "Catalogue Vc range and fz for a tool family / article at a diameter, for this part's material subgroup.",
     "input_schema": {"type": "object", "properties": {
         "family": {"type": "string"}, "dia": {"type": "number"}, "article": {"type": "string"},
         "tool_type": {"type": "string", "description": "e.g. 'Roughing end mill', 'Finishing end mill', 'Slot end mill'"}},
         "required": ["family", "dia"]}},
    {"name": "field_evidence", "description": "CERATIZIT field-trial (MTT) evidence for a family in this material subgroup.",
     "input_schema": {"type": "object", "properties": {"family": {"type": "string"}, "tool_type": {"type": "string"}},
                      "required": ["family"]}},
    {"name": "check_clearance", "description": "Does a tool of this Ø and stick-out reach the feature floor without the holder touching?",
     "input_schema": {"type": "object", "properties": {"feature_id": {"type": "string"}, "tool_dia": {"type": "number"},
                                                       "stickout": {"type": "number"}, "holder_dia": {"type": "number"}},
                      "required": ["feature_id", "tool_dia", "stickout"]}},
    {"name": "calc", "description": "Evaluate an arithmetic expression (+ - * / ** sqrt sin cos tan pi min max round). Example: 'pi*10*8000/1000'.",
     "input_schema": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}},
    {"name": "submit_plan", "description": "Submit the changes to the plan. Call once, at the end.",
     "input_schema": {"type": "object", "properties": {
         "summary": {"type": "string", "description": "2-4 sentences for the engineer."},
         "risks": {"type": "array", "items": {"type": "string"}},
         "changes": {"type": "array", "items": {"type": "object", "properties": {
             "op_id": {"type": "string"},
             "action": {"type": "string", "enum": ["set_params", "swap_article", "set_kind", "note"]},
             "params": {"type": "object", "properties": {
                 "vc": {"type": "number"}, "fz": {"type": "number"}, "ap": {"type": "number"}, "ae": {"type": "number"},
                 "stock_xy": {"type": "number"}, "stock_z": {"type": "number"}, "ramp_deg": {"type": "number"},
                 "coolant": {"type": "string", "enum": ["flood", "mist", "air", "through", "off"]},
                 "entry": {"type": "string"}}},
             "article": {"type": "string"}, "kind": {"type": "string"},
             "reason": {"type": "string"}}, "required": ["op_id", "action", "reason"]}}},
         "required": ["summary", "changes"]}},
]

REVIEW_TOOL = {"name": "submit_review", "description": "Report review findings on the generated programs. Only for the review step.",
               "input_schema": {"type": "object", "properties": {
                   "approve": {"type": "boolean"},
                   "findings": {"type": "array", "items": {"type": "object", "properties": {
                       "op_id": {"type": "string"}, "severity": {"type": "string", "enum": ["info", "warn", "error"]},
                       "message": {"type": "string"}}, "required": ["severity", "message"]}}},
                   "required": ["approve", "findings"]}}


TOOLS_ALL = TOOLS + [REVIEW_TOOL]          # one list for both passes: a different list would miss the cache
CACHE = {"type": "ephemeral"}
SYSTEM_BLOCKS = [{"type": "text", "text": SYSTEM, "cache_control": CACHE}]     # covers tools + system


def _mark_last(msgs: list[dict]) -> None:
    """Move the conversation's cache breakpoint to the newest message."""
    for m in msgs:
        if isinstance(m["content"], list):
            for b in m["content"]:
                b.pop("cache_control", None)
    c = msgs[-1]["content"]
    if isinstance(c, str):
        c = msgs[-1]["content"] = [{"type": "text", "text": c}]
    c[-1]["cache_control"] = CACHE


def _count(usage: dict, resp) -> None:
    u = getattr(resp, "usage", None)
    for k, name in (("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_input_tokens"),
                    ("cache_write", "cache_creation_input_tokens")):
        usage[k] = usage.get(k, 0) + int(getattr(u, name, None) or 0)


def usage_text(u: dict) -> str:
    total = u.get("input", 0) + u.get("cache_read", 0) + u.get("cache_write", 0)
    if not total:
        return ""
    return f"{total} input tokens, {100 * u.get('cache_read', 0) / total:.0f} % read from the prompt cache"


def available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def client():
    import anthropic
    return anthropic.Anthropic(timeout=90, max_retries=2)


# ---------------- safe calculator ----------------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FN = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan, "atan": math.atan, "asin": math.asin,
       "acos": math.acos, "radians": math.radians, "degrees": math.degrees, "log": math.log, "exp": math.exp,
       "min": min, "max": max, "round": round, "abs": abs, "ceil": math.ceil, "floor": math.floor}
_CONST = {"pi": math.pi, "e": math.e}


def calc(expr: str) -> float:
    if len(expr) > 300:
        raise ValueError("expression too long")

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 10:
                raise ValueError("exponent too large")
            return _OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Name) and n.id in _CONST:
            return _CONST[n.id]
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FN and not n.keywords:
            return _FN[n.func.id](*[ev(a) for a in n.args])
        raise ValueError("only arithmetic is allowed")
    return float(ev(ast.parse(expr, mode="eval")))


# ---------------- tool implementations ----------------
class Session:
    def __init__(self, an, plan: MachiningPlan):
        self.an, self.plan = an, plan
        self.material = _Mat(plan.material)
        self.log: list[dict] = []
        self.ops = {o.id: o for s in plan.setups for o in s.operations}

    def run(self, name, args):
        try:
            fn = getattr(self, "t_" + name)
        except AttributeError:
            return {"error": f"unknown tool {name}"}
        try:
            return fn(**(args or {}))
        except Exception as e:  # noqa: BLE001 - report the problem back to the model
            return {"error": str(e)}

    def t_get_part(self):
        r = self.an.result
        return {"file": r["file"], "size_mm": r["size"], "material": {k: r["material"].get(k) for k in
                ("designation", "subgroup", "iso", "hardness_hrc", "status")},
                "machine": self.plan.machine.model_dump(include={"name", "axes", "max_rpm", "max_feed", "taper", "travel"}),
                "setups": [{"id": s["id"], "name": s["name"], "tilt_deg": s["tilt_deg"], "features": s["feature_ids"]}
                           for s in r["setups"]],
                "features": [{"id": f["id"], "kind": f["kind"], "label": f["label"], "qty": f["qty"],
                              **{k: v for k, v in f["dims"].items() if k in ("diameter", "depth", "width", "length",
                                                                             "through", "tolerance", "thread", "l_over_d")}}
                             for f in r["features"] if f["kind"] not in ("marking", "face")][:150],
                "dynamic_options": [{"id": o["id"], "area": o["area"], "label": o["label"], "tool": o["tool"]["family"],
                                     "dia": o["tool"]["dia"]} for o in r.get("dynamic", [])]}

    def t_get_plan(self, setup_id=None):
        out = []
        for s in self.plan.setups:
            if setup_id and s.id != setup_id:
                continue
            for o in s.operations:
                p = o.params
                out.append({"op": o.id, "setup": s.id, "kind": o.kind, "features": o.feature_ids,
                            "tool": {"t": o.tool.t, "article": o.tool.article, "dia": o.tool.dia, "type": o.tool.type,
                                     "family": o.tool.family, "flutes": o.tool.flutes, "ap_max": o.tool.flute_length},
                            "vc": p.vc, "n": p.n, "fz": p.fz, "vf": p.vf, "ap": p.ap, "ae": p.ae, "stock_xy": p.stock_xy,
                            "entry": p.entry, "coolant": p.coolant, "needs_data": o.needs_data})
        return out[:200]

    def t_search_tools(self, kind, family=None, dia=None, min_reach=None, flutes=None, limit=10):
        if not catalog.TF:
            return {"error": "Toolfinder data is not loaded."}
        rows = catalog.TF["endmills" if kind == "endmill" else "drills"]
        out = []
        for r in rows:
            if family and family.lower() not in (r.get("family") or "").lower() and not r["art"].startswith(family):
                continue
            if dia is not None and abs((r.get("dc") or 0) - dia) > 0.005:
                continue
            reach = r.get("apmx") if kind == "endmill" else r.get("lu")
            if min_reach is not None and (reach or 0) < min_reach:
                continue
            if flutes and r.get("z") != flutes:
                continue
            out.append(r)
            if len(out) >= min(int(limit or 10), 25):
                break
        return out

    def t_cutting_data(self, family, dia, article=None, tool_type="Roughing end mill"):
        art = None
        if article and catalog.TF:
            art = next((r for r in catalog.TF["endmills"] if r["art"] == article), None)
        c = catalog.cutting({"family": family, "dia": dia, "type": tool_type}, art, self.material.subgroup)
        return c or {"error": "No catalogue cutting data for this family / material subgroup."}

    def t_field_evidence(self, family, tool_type="Roughing end mill"):
        return catalog.evidence({"family": family, "type": tool_type}, self.material.subgroup, self.material.iso) or {}

    def t_check_clearance(self, feature_id, tool_dia, stickout, holder_dia=None):
        f = next((x for x in self.an.features if x.id == feature_id), None)
        if not f:
            return {"error": "unknown feature"}
        d = f.dims
        depth = d.get("depth") or d.get("length") or 0
        width = d.get("width") or d.get("diameter")
        reasons, fits = [], True
        if stickout < depth + 1:
            fits = False
            reasons.append(f"stick-out {stickout} mm < depth {depth} mm + 1 mm")
        if width and tool_dia > width + 1e-3:
            fits = False
            reasons.append(f"tool Ø{tool_dia} > opening {width} mm")
        hd = holder_dia or max(2 * tool_dia, tool_dia + 10)
        if width and hd > width and stickout < depth + 3:
            reasons.append("holder wider than the opening: keep ≥ 3 mm above the feature top")
        return {"fits": fits, "depth": depth, "opening": width, "ld": round(stickout / tool_dia, 2), "notes": reasons}

    def t_calc(self, expression):
        return {"value": calc(expression)}


class _Mat:
    def __init__(self, m):
        self.subgroup, self.iso, self.status = m.get("subgroup"), m.get("iso"), m.get("status")


# ---------------- applying changes ----------------
def apply_changes(sess: Session, changes: list[dict]) -> tuple[list, list]:
    applied, rejected = [], []
    mach = sess.plan.machine
    for ch in changes or []:
        op = sess.ops.get(ch.get("op_id"))
        why = ch.get("reason", "")
        if not op:
            rejected.append({**ch, "rejected": "unknown operation"})
            continue
        act = ch.get("action")
        try:
            if act == "note":
                op.notes.append("AI: " + why)
            elif act == "set_kind":
                k = ch.get("kind")
                if k not in KINDS_SWAP.get(op.kind, set()):
                    raise ValueError(f"cannot change {op.kind} to {k}")
                op.kind = k
                op.notes.append(f"AI: strategy changed to {k} – {why}")
            elif act == "swap_article":
                if not catalog.TF:
                    raise ValueError("catalogue not loaded")
                art = ch.get("article")
                rows = catalog.TF["drills" if op.kind in DRILLING else "endmills"]
                r = next((x for x in rows if x["art"] == art), None)
                if not r:
                    raise ValueError(f"article {art} is not in the Toolfinder catalogue")
                if abs((r.get("dc") or 0) - op.tool.dia) > 0.005:
                    raise ValueError(f"article Ø{r.get('dc')} differs from the operation's Ø{op.tool.dia}")
                op.tool.article, op.tool.description = r["art"], r.get("desc")
                op.tool.flutes = r.get("z") or op.tool.flutes
                op.tool.flute_length = r.get("apmx") or r.get("lu") or op.tool.flute_length
                op.notes.append(f"AI: article {art} – {why}")
            elif act == "set_params":
                _apply_params(op, ch.get("params") or {}, mach, sess)
                op.notes.append("AI: " + why)
            else:
                raise ValueError(f"unknown action {act}")
            applied.append(ch)
        except ValueError as e:
            rejected.append({**ch, "rejected": str(e)})
    return applied, rejected


def _apply_params(op, prm, mach, sess):
    p = op.params
    new = p.model_copy()
    cat = catalog.cutting({"family": op.tool.family, "dia": op.tool.dia, "type": op.tool.type},
                          {"art": op.tool.article or "", "z": op.tool.flutes}, sess.material.subgroup) \
        if op.tool.dia else None
    if "vc" in prm:
        if not cat or not cat.get("vc_range") or cat["vc_range"][0] is None:
            raise ValueError("no catalogue Vc range to check against")
        lo, hi = cat["vc_range"]
        if not (lo - 1e-6 <= prm["vc"] <= hi + 1e-6):
            raise ValueError(f"Vc {prm['vc']} outside the catalogue range {lo}–{hi} m/min")
        new.vc = prm["vc"]
    if "fz" in prm:
        # reference: the planned fz (catalogue value, with chip thinning on trochoidal ops), else the catalogue fz
        base = p.fz or (cat or {}).get("fz")
        if not base:
            raise ValueError("no catalogue fz to check against")
        if not (0.8 * base - 1e-9 <= prm["fz"] <= 1.2 * base + 1e-9):
            raise ValueError(f"fz {prm['fz']} outside ±20 % of the catalogue-based {base}")
        new.fz = prm["fz"]
    if "ap" in prm:
        lim = op.tool.flute_length or op.tool.dia * 3
        if not (0 < prm["ap"] <= lim + 1e-6):
            raise ValueError(f"ap {prm['ap']} beyond the tool's ap max {lim}")
        new.ap = prm["ap"]
    if "ae" in prm:
        if not (0 < prm["ae"] <= op.tool.dia + 1e-6):
            raise ValueError(f"ae {prm['ae']} beyond the tool Ø {op.tool.dia}")
        new.ae = prm["ae"]
    for k in ("stock_xy", "stock_z"):
        if k in prm:
            if not (0 <= prm[k] <= 2):
                raise ValueError(f"{k} {prm[k]} outside 0–2 mm")
            setattr(new, k, prm[k])
    if "ramp_deg" in prm:
        if not (0.5 <= prm["ramp_deg"] <= 15):
            raise ValueError("ramp angle outside 0.5–15°")
        new.ramp_deg = prm["ramp_deg"]
    for k in ("coolant", "entry"):
        if k in prm:
            setattr(new, k, prm[k])
    if new.vc and op.tool.dia:
        n = new.vc * 1000 / (math.pi * op.tool.dia)
        if n > mach.max_rpm:
            raise ValueError(f"n {n:.0f} rpm above the machine's {mach.max_rpm}")
        new.n = int(round(n))
    if new.fz and new.n and op.tool.flutes:
        vf = new.fz * op.tool.flutes * new.n
        if vf > mach.max_feed:
            raise ValueError(f"vf {vf:.0f} mm/min above the machine's {mach.max_feed}")
        new.vf = int(round(vf))
    new.source = (p.source or "") + " · AI-adjusted within catalogue limits"
    op.params = new
    op.needs_data = not (new.vf or op.kind in DRILLING and new.f_rev)


# ---------------- loops ----------------
def _blocks(resp):
    return [b for b in resp.content]


def refine(an, plan: MachiningPlan, cl=None, note: str = "") -> dict:
    """Run the strategy pass. Returns {"plan", "summary", "risks", "applied", "rejected", "log"}."""
    if cl is None:
        if not available():
            return {"plan": plan, "summary": None, "risks": [], "applied": [], "rejected": [],
                    "log": [], "error": "ANTHROPIC_API_KEY is not set: AI strategy is off."}
        cl = client()
    sess = Session(an, plan)
    msgs = [{"role": "user", "content": "Review and improve this machining plan. Start with get_part and get_plan."
             + (f"\nEngineer's note: {note}" if note else "")}]
    final = None
    usage: dict = {}
    t0 = time.time()
    for _turn in range(MAX_TURNS):
        _mark_last(msgs)
        resp = cl.messages.create(model=MODEL, max_tokens=4000, system=SYSTEM_BLOCKS, tools=TOOLS_ALL, messages=msgs)
        _count(usage, resp)
        blocks = _blocks(resp)
        msgs.append({"role": "assistant", "content": [_dump(b) for b in blocks]})
        uses = [b for b in blocks if getattr(b, "type", "") == "tool_use"]
        if not uses:
            break
        results = []
        for b in uses:
            if b.name == "submit_plan":
                final = b.input
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": "received"})
                continue
            out = sess.run(b.name, b.input)
            sess.log.append({"tool": b.name, "input": b.input, "ok": "error" not in (out if isinstance(out, dict) else {})})
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out)[:20000]})
        msgs.append({"role": "user", "content": results})
        if final is not None:
            break
    if final is None:
        return {"plan": plan, "summary": None, "risks": [], "applied": [], "rejected": [], "log": sess.log, "usage": usage,
                "error": "Claude did not submit a plan; the rule-based plan is used."}
    applied, rejected = apply_changes(sess, final.get("changes", []))
    if applied:
        plan.source = "deterministic + Claude"
    plan.notes.append(f"AI strategy pass ({MODEL}): {len(applied)} change(s) applied, {len(rejected)} rejected, "
                      f"{time.time() - t0:.0f} s" + (f", {usage_text(usage)}" if usage_text(usage) else "") + ".")
    return {"plan": plan, "summary": final.get("summary"), "risks": final.get("risks", []), "applied": applied,
            "rejected": rejected, "log": sess.log, "usage": usage}


def review(plan: MachiningPlan, reports: dict, cl=None, sim: dict | None = None, load: dict | None = None,
           access: list | None = None, job=None) -> dict | None:
    """Second pass: Claude reads the verifier reports, the stock simulation, the simulated engagement and the
    access review with the plan; findings are advisory."""
    if cl is None:
        if not available():
            return None
        cl = client()
    compact = {"machine": plan.machine.name, "ops": [{"op": o.id, "kind": o.kind, "tool": o.tool.dia, "vc": o.params.vc,
                                                     "n": o.params.n, "vf": o.params.vf, "ap": o.params.ap, "ae": o.params.ae,
                                                     "coolant": o.params.coolant, "needs_data": o.needs_data}
                                                    for s in plan.setups for o in s.operations][:200],
               "verifier": {k: {"ok": v["ok"], "items": v["items"][:30], "stats": v["stats"],
                                "cycle": {c: (v.get("cycle") or {}).get(c) for c in ("total_min", "programmed_min",
                                                                                     "tool_changes")}}
                            for k, v in reports.items()},
               "simulation": {k: {"gouges": {g: v["gouges"][g] for g in ("count", "max_depth", "worst")},
                                  "rapid_hits": v["rapid_hits"][:10], "rest": v["rest"], "removed_cm3": v["removed_cm3"]}
                              for k, v in (sim or {}).items()},
               "engagement": {k: v.get("summary") for k, v in (load or {}).items() if v.get("summary")},
               "access_review": [{x: a[x] for x in ("op", "setup", "kind", "dia", "reason")} for a in (access or [])]}
    if job is not None:
        compact["stock"] = {k: job.stock.summary()[k] for k in ("label", "volume_cm3", "part_cm3", "warnings")}
        compact["datums"] = {k: {"wcs": d.code, "clamping": d.base, "origin": d.origin_text, "tilt": round(d.tool_angle, 1),
                                 "checks": [c["msg"] for c in d.checks]} for k, d in job.datums.items()}
    resp = cl.messages.create(model=MODEL, max_tokens=2000, system=SYSTEM_BLOCKS, tools=TOOLS_ALL,
                              tool_choice={"type": "tool", "name": "submit_review"},
                              messages=[{"role": "user", "content": [
                                  {"type": "text", "text": "Review the generated NC programs' plan, the stock and work "
                                   "offsets, the verifier report, the stock simulation (gouges, rapids into material, rest "
                                   "stock), the simulated engagement per operation (air cutting, overload, chip thickness "
                                   "vs plan) and the access review. Call submit_review once."},
                                  {"type": "text", "text": json.dumps(compact)[:60000]}]}])
    usage: dict = {}
    _count(usage, resp)
    for b in _blocks(resp):
        if getattr(b, "type", "") == "tool_use" and b.name == "submit_review":
            return {**b.input, "usage": usage}
    return None


def _dump(b):
    if hasattr(b, "model_dump"):
        return b.model_dump(exclude_none=True)
    if getattr(b, "type", "") == "tool_use":
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
    return {"type": "text", "text": getattr(b, "text", "")}
