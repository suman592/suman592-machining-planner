# Machining Planner – Phase 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A deployable web app that takes a STEP/STP/IGES model (+ optional drawing PDF) and returns features, setups, operations, CERATIZIT tooling, a 3D planner with hover dimensions, and an Excel plan.

**Architecture:** Python package `mplanner` (OpenCascade via cadquery-ocp) does geometry → features → setups → tooling. FastAPI serves a job API, a static three.js front end and an MCP endpoint. One Docker image deployed to a private Hugging Face Space by GitHub Actions.

**Tech Stack:** Python 3.11+, cadquery-ocp, FastAPI, uvicorn, openpyxl, pypdf, PyYAML, mcp 2.x (`MCPServer`), three.js r128 (vendored), pytest, Playwright.

**Spec:** Claude Doc "Machining Planner App – Design (Phase 1)" (https://claude.ai/artifact/4srzY2ZZEGp1KPR5juJX5J); summary in `docs/design.md`.

## Global Constraints

- Input: `.step`, `.stp`, `.iges`, `.igs` up to 20 MB; optional drawing `.pdf`.
- No default material. Material comes from the uploaded drawing and is mapped to `mplanner/data/materials.yaml`; if unmatched, the user must pick one before tooling runs.
- Hardness gates: BlueLine from 45 HRC; drills beyond WTX-UNI rating (>54 HRC) flagged for a hard-material drill.
- Every tool recommendation carries `reason`, `alternative`, `confidence`. Never invent article numbers.
- Customer files are never committed, logged or stored after analysis; cache keeps derived results only, TTL 24 h.
- Golden (Meril) parts live in `tests/golden/private/` which is git-ignored; golden tests skip when the files are absent.
- Analysis of a golden part < 15 s on CI hardware.

## Review Focus

1. Corrupt or empty file → HTTP 400 with a readable message, never a 500 (test in Task 7).
2. Inch-unit STEP → dimensions converted to mm (test in Task 1).
3. PDF with no material line → `material.status == "unresolved"` and tooling withheld (test in Task 4).
4. Same file uploaded twice → second call returns cached result without re-analysis (test in Task 7).
5. Through hole crossing a slot (interrupted cylinder) still reported as one hole chain (golden test, Task 2).

---

### Task 1: Geometry loader and face table
**Files:** `mplanner/geometry.py`, `tests/test_geometry.py`, `tests/conftest.py` (synthetic part builders)
**Produces:** `load_shape(path) -> TopoDS_Shape`; `face_table(shape) -> list[FaceRec]` (`id, kind['plane'|'cylinder'|'cone'|'torus'|'free'], area, bbox, normal|axis, radius, span_deg, concave, centre, semi_angle`); `ray_hit(shape, point, direction) -> (distance, face_id)|None`.
- [ ] Tests: block 20×20×10 with Ø3.30 through hole → one concave cylinder r=1.65 span 360; inch STEP scaled ×25.4; `ray_hit` from hole wall finds opposite wall at 3.30.
- [ ] Implement, run, commit.

### Task 2: Feature recognisers
**Files:** `mplanner/features.py`, `tests/test_features.py`, `tests/test_golden.py`
**Consumes:** Task 1. **Produces:** `recognize(shape, faces, callouts) -> list[Feature]`, `Feature(id, kind, label, dims: dict, face_ids, axis, approach, qty)`; kinds: `hole`, `counterbore`, `thread`, `slot`, `floor`, `inclined_floor`, `undercut`, `chamfer`, `taper`, `concave_radius`, `convex_radius`, `face`, `profile`.
- [ ] Synthetic tests: thru hole; Ø6.5 + Ø9.5↓11 counterbore chain; 1.40 slot; 30° oblique hole; Ø5.0 hole + drawing "M6" → thread M6; pocket floor depth; 45° chamfer cone; undercut roof (ray along normal blocked).
- [ ] Golden tests (skip if absent): cutting block → 5 holes Ø3.30, 2 Ø6.50 with Ø9.50 cbore 11.0 deep, 5 slots 1.40, M6 thread; tibial → 6 holes Ø3.30, 2 holes Ø4.00 tilted 3°, inclined floor 3°, undercut roof at 2.03 above pocket floor, 7° taper.
- [ ] Implement (holes by coaxial concave cylinders span ≥180°; slots by ray-paired antiparallel planes gap ≤ 6 mm; undercut = plane whose ray along its normal is blocked and is not a slot wall), run, commit.

### Task 3: Setups
**Files:** `mplanner/setups.py`, `tests/test_setups.py`
**Produces:** `plan_setups(features) -> list[Setup(id, approach, tilt_deg, feature_ids)]`; locating holes first.
- [ ] Test: features with approaches +Y, −Y, 30°, 45° → 4 setups, tilted ones flagged 3+2. Implement, commit.

### Task 4: Material library + drawing reader
**Files:** `mplanner/data/materials.yaml`, `mplanner/materials.py`, `mplanner/drawing.py`, tests.
**Produces:** `read_drawing(pdf_bytes) -> Drawing(text, material_text, callouts{toleranced:set[float], threads:set[str]})`; `resolve_material(text) -> Material(status, designation, iso_group, subgroup, rm, kc11, mc, hardness_hrc:(lo,hi)|None)`.
- [ ] Tests: cutting-block style text "UNS S17400 for 17-4PHH900" → P.4.2, 40–44 HRC; "Ti-6Al-4V" → S.3.2; no material line → unresolved; stacked tolerance "+0.05 / 3.30 0.00" and "6.50±0.06" → toleranced {3.30, 6.50}; "M6 X 1.0" → threads {"M6"}.

### Task 5: Tooling engine
**Files:** `mplanner/data/rules.yaml`, `mplanner/tooling.py`, `tests/test_tooling.py`
**Produces:** `recommend(features, material, machine) -> list[Step(op, feature_id, tool: ToolRec(id, type, dia, reach, family, reason, alternative, confidence))]`.
- [ ] Table tests: P.4.2 40 HRC Ø3.30 toleranced hole L/D 4.5 → WTX-UNI Ø3.20 + reamer Ø3.32; L/D 5.7 → 8×D drill; oblique → WTX-180 start; slot 1.40 → Wire EDM; pocket min R4.06 → SilverLine 50974/50975 Ø8 + 50991 Ø6; 47 HRC → BlueLine; S group → ISO S / WTX-Ti; unresolved material → no steps, warning.

### Task 6: Outputs (mesh, face info, Excel, offline HTML)
**Files:** `mplanner/mesh.py`, `mplanner/excel.py`, `mplanner/offline.py`, tests.
**Produces:** `build_mesh(shape, faces) -> bytes` (`MPM1` header + Float32 positions + Uint32 indices + Uint32 face tri-starts + Float32 edges); `face_info(face, features) -> {big, lines, call}`; `build_workbook(result) -> bytes`; `build_offline(result, mesh) -> str`.
- [ ] Tests: mesh round-trip counts; workbook has sheets Overview, Feature Register, Operation Plan, Tool List, Surface Dimensions, Cutting Data with zero formula errors.

### Task 7: API + cache + progress
**Files:** `mplanner/api.py`, `mplanner/jobs.py`, `tests/test_api.py`
- [ ] Endpoints per spec; tests: bad file → 400; analyze synthetic part → features; second upload cached; Excel download content-type.

### Task 8: MCP endpoint
**Files:** `mplanner/mcp_server.py`, `tests/test_mcp.py` — tools `analyze_part`, `get_features`, `get_operation_plan`, `get_tool_plan`, `explain_recommendation`, `add_correction`, `export`; bearer token `MCP_TOKEN`.

### Task 9: Front end
**Files:** `web/index.html`, `web/app.js`, `web/vendor/three.min.js`, `web/vendor/OrbitControls.js`; Playwright test `tests/e2e/test_ui.py` (upload synthetic part → hover shows "Ø 3.300").

### Task 10: Hooks, CI, deploy
**Files:** `.claude/settings.json`, `.pre-commit-config.yaml`, `.github/workflows/ci.yml`, `Dockerfile`, `space/README.md`, `CLAUDE.md`.
- [ ] CI: ruff + pytest (golden skipped) → on `main` push, create/update private Space `<hf-user>/machining-planner` with `HF_TOKEN` secret.
