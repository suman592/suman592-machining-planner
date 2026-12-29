# Machining Planner – project rules

Owner: Suman Chandra (CERATIZIT India). Users: CERATIZIT project engineers doing drawing study and proposals.

## Hard rules
- **No customer files in git.** The repo is public. Real parts (STEP/IGES/PDF) live only in `tests/golden/private/`, which is git-ignored. Never commit, log or echo their content.
- **No default material.** Material comes from the drawing on every upload, or from the user. If neither, tooling is withheld with a warning.
- **Never invent CERATIZIT article numbers, prices, Vc/fz or tool-life figures.** Every tool carries a confidence tag (Validated / Chart-fallback / Critical-learning / Special – check catalogue).
- Secrets (`HF_TOKEN`, `MCP_TOKEN`) are only read from the environment. Never print them.
- Uploaded files are processed in memory; only the derived result is cached (24 h, keyed by SHA-256).

## Workflow
- TDD: write the failing test first (synthetic parts in `tests/conftest.py`), then the code.
- Golden expectations in `tests/test_golden.py` change only when the user confirms a real-part result.
- `ruff check .` and `pytest -q` must pass before every commit.

## Layout
- `mplanner/geometry.py` load + face table + ray casting (OpenCascade via cadquery-ocp)
- `mplanner/features.py` feature recognition; `setups.py` setups; `tooling.py` CERATIZIT tool rules
- `mplanner/drawing.py` PDF material/tolerance/thread reader; `materials.py` + `data/materials.yaml` ISO subgroup library
- `mplanner/jobsetup.py` raw stock, WCS / MCS per setup (Datum converts toolpath frame → NC program), stock-removal ops
- `mplanner/pipeline.py` orchestration; `api.py` FastAPI; `mcp_server.py` MCP tools; `jobs.py` job store
- `web/` viewer (three.js r128 vendored, no build step)
