# Machining Planner – design (phase 1)

## Intent
Cut drawing-study and proposal time for CERATIZIT project engineers: from a 3D model (and its drawing) to features, setups, operations and CERATIZIT tooling, shown on the part itself.

## Decisions
- **Option A**: Python server with OpenCascade (cadquery-ocp) does all geometry; the browser only renders. Chosen over in-browser OCC (WASM) for speed on real parts and one engine for app, Excel and MCP.
- **Inputs**: STEP/STP/IGES (≤20 MB) + optional drawing PDF. 2D-only input (DWG/DXF) is deferred.
- **Material**: read from the drawing on every upload and mapped to the CERATIZIT ISO subgroup library (`data/materials.yaml`). No default. Explicit user choice overrides the drawing.
- **Tooling rules**: CT-SCM selection logic (chart order, hardness gate ≥45 HRC BlueLine, ≥50 HCR, SilverLine series by ae/Dc band), WTX drill family by material/geometry/reach, ream when the tolerance band is <0.1 mm, Wire EDM for slots <2.0 mm or depth/width >6. Confidence tag on every tool; no invented article numbers.
- **Delivery**: FastAPI + job store (thread pool, SHA-256 cache, 24 h TTL, SSE progress); binary mesh (MPM1) with per-face triangle ranges so the viewer maps hover → B-rep face → dimension.
- **Agent access**: MCP server at `/mcp`, token-gated (`MCP_TOKEN`).
- **Feedback loop**: per-feature corrections stored as JSONL for the next iteration of the rules.
- **Hosting**: private Hugging Face Space (Docker), deployed from GitHub Actions on push to `main`.

## Known limits (phase 1)
- Modelled thread cores at major diameter are not recognised as threads without a drawing callout.
- Freeform parts can produce many 3+2 setups; setup merging is basic.
- Cutting data is a template until the catalogue Vc/fz tables are loaded.
