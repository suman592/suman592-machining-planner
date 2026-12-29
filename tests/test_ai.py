"""M5: Claude strategy layer – tools, validation of changes, fallback, review (API mocked)."""
import copy
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
from mplanner import aistrategy as ai
from mplanner import camplan, catalog, ctdata
from mplanner.pipeline import analyze


@pytest.fixture(autouse=True)
def data():
    catalog.set_data(ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML), ctdata.parse_guide(GUIDE_HTML))
    yield
    catalog.set_data(None, None)


@dataclass
class Use:
    id: str
    name: str
    input: dict
    type: str = "tool_use"


@dataclass
class Text:
    text: str
    type: str = "text"


@dataclass
class Resp:
    content: list
    stop_reason: str = "tool_use"


class FakeClient:
    """Plays a scripted conversation and records what the app sent."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.messages = self

    def create(self, **kw):
        self.calls.append(copy.deepcopy(kw))
        step = self.script.pop(0)
        return Resp(step(kw) if callable(step) else step)


def setup_plan(path):
    an = analyze(path.read_bytes(), path.name, material_subgroup="P.1.2")
    return an, camplan.build_plan(an.result, prefer_dynamic=False)


def rough(plan):
    return next(o for s in plan.setups for o in s.operations if o.kind == "pocket_rough")


def test_calc_is_arithmetic_only():
    assert ai.calc("pi*10*8000/1000") == pytest.approx(251.327, rel=1e-4)
    assert ai.calc("sqrt(16)+max(1,2)") == 6
    for bad in ("__import__('os')", "open('x')", "[1]*9**9", "a.b", "2**100"):
        with pytest.raises(ValueError):
            ai.calc(bad)


def test_no_key_returns_rule_plan(monkeypatch, part_deep_pocket):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    an, plan = setup_plan(part_deep_pocket)
    out = ai.refine(an, plan)
    assert out["plan"] is plan and "not set" in out["error"]


def test_tool_loop_and_validated_changes(part_deep_pocket):
    an, plan = setup_plan(part_deep_pocket)
    r = rough(plan)
    script = [
        [Text("Looking at the part."), Use("u1", "get_part", {}), Use("u2", "get_plan", {})],
        [Use("u3", "search_tools", {"kind": "endmill", "dia": 10, "min_reach": 15}),
         Use("u4", "cutting_data", {"family": "SilverLine 50974", "dia": 10}),
         Use("u5", "calc", {"expression": "0.3*10"})],
        [Use("u6", "submit_plan", {"summary": "Lighter ae, longer tool.", "risks": ["deep pocket"], "changes": [
            {"op_id": r.id, "action": "set_params", "params": {"ae": 3.0, "ap": 12}, "reason": "rigidity"},
            {"op_id": r.id, "action": "set_params", "params": {"vc": 500}, "reason": "faster"},
            {"op_id": r.id, "action": "swap_article", "article": "50975100", "reason": "reach"},
            {"op_id": r.id, "action": "swap_article", "article": "99999999", "reason": "made up"},
            {"op_id": r.id, "action": "set_kind", "kind": "pocket_trochoidal", "reason": "dynamic"},
            {"op_id": "NOPE", "action": "note", "reason": "x"}]})],
    ]
    fc = FakeClient(script)
    out = ai.refine(an, plan, cl=fc)
    assert [c["tool"] for c in out["log"]] == ["get_part", "get_plan", "search_tools", "cutting_data", "calc"]
    assert all(x["ok"] for x in out["log"])
    rej = {(c["action"], c.get("article") or str(c.get("params"))): c["rejected"] for c in out["rejected"]}
    assert any("outside the catalogue range" in v for v in rej.values())          # Vc 500 refused
    assert any("not in the Toolfinder" in v for v in rej.values())               # invented article refused
    assert any(c["op_id"] == "NOPE" for c in out["rejected"])
    r2 = rough(plan) if any(o.kind == "pocket_rough" for s in plan.setups for o in s.operations) else \
        next(o for s in plan.setups for o in s.operations if o.id == r.id)
    assert r2.params.ae == 3.0 and r2.params.ap == 12 and r2.tool.article == "50975100"
    assert r2.kind == "pocket_trochoidal" and plan.source == "deterministic + Claude"
    # tool results went back to the model
    sent = fc.calls[1]["messages"][-1]["content"]
    assert all(b["type"] == "tool_result" for b in sent)
    assert fc.calls[0]["tools"] and fc.calls[0]["system"][0]["text"].startswith("You are a senior CNC")


def test_missing_submit_falls_back(part_deep_pocket):
    an, plan = setup_plan(part_deep_pocket)
    out = ai.refine(an, plan, cl=FakeClient([[Text("I am done.")]]))
    assert "did not submit" in out["error"] and plan.source == "deterministic"


def test_fz_limits(part_deep_pocket):
    an, plan = setup_plan(part_deep_pocket)
    r = rough(plan)
    if not r.params.fz:
        pytest.skip("no catalogue fz for this tool in the fixture")
    sess = ai.Session(an, plan)
    ok, bad = ai.apply_changes(sess, [{"op_id": r.id, "action": "set_params", "params": {"fz": r.params.fz * 1.1}, "reason": "a"},
                                      {"op_id": r.id, "action": "set_params", "params": {"fz": r.params.fz * 3}, "reason": "b"}])
    assert len(ok) == 1 and "±20 %" in bad[0]["rejected"]


def test_review_pass(part_deep_pocket):
    an, plan = setup_plan(part_deep_pocket)
    fc = FakeClient([[Use("r1", "submit_review", {"approve": True, "findings": [{"severity": "info", "message": "ok"}]})]])
    out = ai.review(plan, {"OP10": {"ok": True, "items": [], "stats": {}}}, cl=fc)
    assert out["approve"] and fc.calls[0]["tool_choice"] == {"type": "tool", "name": "submit_review"}


def test_review_sees_simulation_engagement_and_access(part_deep_pocket):
    import json
    an, plan = setup_plan(part_deep_pocket)
    fc = FakeClient([[Use("r1", "submit_review", {"approve": False, "findings": []})]])
    sim = {"OP10": {"gouges": {"count": 3, "max_depth": 0.4, "worst": [{"op": "OP10-01"}]}, "rapid_hits": [],
                    "rest": {"max_mm": 0.2}, "removed_cm3": 12.0}}
    load = {"OP10-01": {"summary": {"air_pct": 40.0}, "view": []}}
    acc = [{"op": "OP10-02", "setup": "OP10", "kind": "drill", "dia": 3.2, "reason": "blind hole under an overhang",
            "options": []}]
    ai.review(plan, {"OP10": {"ok": True, "items": [], "stats": {}}}, cl=fc, sim=sim, load=load, access=acc)
    sent = json.loads(fc.calls[0]["messages"][0]["content"][-1]["text"])
    assert sent["simulation"]["OP10"]["gouges"]["count"] == 3
    assert sent["engagement"]["OP10-01"]["air_pct"] == 40.0
    assert sent["access_review"][0]["reason"].startswith("blind")


def _marks(call):
    return [(i, j) for i, m in enumerate(call["messages"]) for j, b in enumerate(m["content"]) if "cache_control" in b]


def test_prompt_cache_prefix_is_fixed_and_the_breakpoint_moves(part_deep_pocket):
    an, plan = setup_plan(part_deep_pocket)
    fc = FakeClient([[Use("u1", "get_part", {}), Use("u2", "get_plan", {})], [Use("u3", "calc", {"expression": "1+1"})],
                     [Use("u4", "submit_plan", {"summary": "ok", "changes": []})]])
    ai.refine(an, plan, cl=fc)
    a, b, c = fc.calls
    assert a["system"] == b["system"] == c["system"] and a["tools"] == b["tools"] == c["tools"]
    assert a["system"][-1]["cache_control"] == {"type": "ephemeral"}
    for call in fc.calls:                                       # one moving mark, on the last block of the last message
        n = len(call["messages"]) - 1
        assert _marks(call) == [(n, len(call["messages"][n]["content"]) - 1)]
    strip = lambda ms: [[{k: v for k, v in b.items() if k != "cache_control"} for b in m["content"]] for m in ms]  # noqa: E731
    assert strip(b["messages"])[:len(a["messages"])] == strip(a["messages"])       # earlier turns are never rewritten
    fr = FakeClient([[Use("r1", "submit_review", {"approve": True, "findings": []})]])
    ai.review(plan, {}, cl=fr)
    assert fr.calls[0]["system"] == a["system"] and fr.calls[0]["tools"] == a["tools"]      # review reuses the prefix


def test_cache_usage_is_reported(part_deep_pocket):
    an, plan = setup_plan(part_deep_pocket)

    class Client(FakeClient):
        def create(self, **kw):
            r = super().create(**kw)
            r.usage = SimpleNamespace(input_tokens=100, output_tokens=10, cache_read_input_tokens=900,
                                      cache_creation_input_tokens=0)
            return r
    out = ai.refine(an, plan, cl=Client([[Use("u4", "submit_plan", {"summary": "ok", "changes": []})]]))
    assert out["usage"]["cache_read"] == 900 and any("90 % read from the prompt cache" in n for n in plan.notes)
