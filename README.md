---
title: Machining Planner
emoji: 🛠️
colorFrom: red
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
license: other
short_description: 3D model to machining operations and CERATIZIT tools
---

# Machining Planner

Upload a 3D model (STEP / STP / IGES) and, optionally, its drawing PDF. The app returns:

- **Features** recognised from the B-rep: holes (through/blind, counterbore, tilted, threaded, toleranced), tapers, slots, floors, inclined floors, undercuts, radii, chamfers, angled faces, markings.
- **Material** read from the drawing on every upload and matched to the CERATIZIT ISO subgroup library. There is no default material: if the drawing does not state one, tooling is withheld until the user picks it.
- **Setups and operations** in machining order, with 3+2 tilts where needed and Wire EDM where milling is not practical.
- **CERATIZIT tooling**: SC drills (WTX-UNI, WTX-180, WTX-Ti, WTX-Deep UNI), SilverLine / BlueLine / HCR / ISO S end mills by series band, SC reamers in 1/100 mm sizes, thread mills. Every tool carries a confidence tag; article numbers are never invented.
- **Dynamic (trochoidal) milling layer**: slots, cavities and deep open shoulders are classified from the walls around each floor; where a dynamic path pays off (depth ≥ 1×D) the app proposes it next to the conventional roughing step: CCR family by material (CCR UNI, CCR VA, CCR TI, CCR H, CCR ALU), cutter Ø ≤ 70 % of the width, cutting-length class, ap / axial levels, ae band, chip-thinning feed factor and entry, with CERATIZIT reference cases.
- **CERATIZIT data**: on the owner's Data page, *Refresh from Toolfinder* imports the drill and end-mill catalogue (no prices) and *Upload guide* imports the SC End Mill Application Guide MASTER. The plan then shows real article numbers, catalogue Vc/fz per material subgroup and CERATIZIT field evidence.
- **CAM**: a standard machining plan (operations, tools, Vc/n/fz/vf, ap/ae, stock, entry, coolant), collision-aware 2.5D toolpaths from the B-rep, Fanuc-style NC programs per setup and a verifier (travel, rpm, feed, coolant, G43, rapids). Optional Claude strategy pass (set `ANTHROPIC_API_KEY`): Claude proposes changes through tools; the server accepts only catalogue articles and catalogue-range data. Programs are for proposal and review: verify in your CAM simulation before machining.
  - **Gouge protection**: every 2.5D cut is clipped against the finished part (material above each level, offset by the tool radius and stock); hole entries under an overhang are reported as not reachable instead of being drilled.
  - **Stock simulation** per setup (height map): removed volume, rest stock, gouges (with the operation that caused them), rapids into material; viewable as a coloured stock model.
  - **Cycle time** from the G-code with the machine's acceleration, corner speed (junction deviation), canned-cycle pecks and tool changes; **chip-load map** of the simulated engagement (ae/D, chip thickness vs plan, air cutting).
  - **3D finishing** of freeform faces with OpenCAMLib drop-cutter raster, plus a Z-level (waterline) pass where the surface is steep (gouge-free against the whole part; needs Python 3.11, see `docs/licenses/THIRD_PARTY_NOTICES.md`).
  - **Hole access**: through holes under an overhang are moved to a setup on the other side; holes that cannot be reached from any side are listed for an access decision (sequence, angled head, special tool, design change).
  - **Job setup** (before Generate): raw stock (relative / fixed size box, cylinder, tube, casting / forging contour plus allowance, or an uploaded solid), optional dovetail clamping base, WCS axes and origin per setup (picked in 3D), work offsets G54 to G54.1 P48, planned MCS register and travel check. Every setup is simulated from what the earlier ones left; facing and outline roughing are added for the allowance. Tilted setups on 5-axis share a clamping through G68.2.
  - **Prompt caching**: tools, system prompt and conversation are cached between the turns of the Claude strategy pass and the review; the share read from the cache is shown in the plan notes.
  - **Fusion script**: a Python script that rebuilds the setups (same WCS), CERATIZIT tools and operations in Autodesk Fusion CAM (needs a licence that allows commercial use).
- **Tool sizing from the master catalogue** (owner's Data page → *Master catalogue*: SCD drill catalogue, end-mill portfolio, SilverLine PDF, SC Advisor workbook; prices dropped). Each tool is sized from the feature's cutting contact: drill Ø and usable length (LU ≥ depth + point + break-through, IK above 3×D), end-mill Ø window, APMX ≥ contact length (or step-down passes) and reach/neck from the local part height. The item code and description come from the best family for the ISO group and operation (SC Advisor matrix). When no standard article fits, the tool is marked **Special** with the dimensions to quote (Ø, LU/APMX, reach, neck Ø, RE, point/shoulders).
- **Stepped / concentric holes**: the smallest Ø is drilled first, then the larger steps inside out (drill, plunge counterbore, or helical hole milling). A **special step drill** is proposed when the steps call for one (or as an option for a series of identical stepped holes), with each step's Ø, length from the entry and shoulder form.
- **Assemblies**: a multi-part STEP is split into its components (names from the product structure; identical parts grouped with a quantity; ISO/DIN standard parts flagged as purchased). The viewer shows a clean **exploded view** (each part leaves along the direction it can come out, stacked so nothing overlaps); pick a part to open its own plan (operations, tooling, CAM). The **Assembly** tab sets the machining sequence and shows the combined plan with one consolidated tool list; the assembly Excel has the components, the full sequence and the consolidated tools.
- **3D planner**: click an operation, tool or feature to highlight its faces; hover any face for its real dimension; 360° view, x-ray, colour map and section planes.
- **Exports**: Excel workbook (feature register, operation plan, tool list, surface dimensions, cutting-data sheet) and a single-file offline HTML planner.

Uploaded files are analysed in memory and are not stored. Results are cached for 24 h by file hash.

## Licence keys (hosted version)

The hosted app is locked until the Space has an `ADMIN_KEY` secret. Then every user signs in with a personal
licence key (`MPL-XXXX-XXXX-XXXX-XXXX`). The owner creates, revokes and extends keys on `/admin`, and sees who
analysed which file and when. Only key hashes are stored, in a private dataset (`<hf-user>/machining-planner-licences`).
Exports are stamped "Licensed to <name>". MCP clients use their licence key as the bearer token.
Your own desktop copy needs no key. Proprietary: see `LICENSE`.

## Run locally

With Docker (any OS):

```bash
docker build -t machining-planner https://github.com/suman592/suman592-machining-planner.git#main
docker run --rm -p 7860:7860 machining-planner
# open http://localhost:7860
```

Without Docker (Python 3.11 or 3.12):

```bash
git clone https://github.com/suman592/suman592-machining-planner
cd suman592-machining-planner
sudo apt install poppler-utils           # pdftotext for drawings
pip install -e ".[dev]"
uvicorn mplanner.api:app --reload --port 7860
```

## Tests

```bash
pytest -q                     # unit, API, MCP and browser tests on synthetic parts
pytest -q -m golden           # real-part checks; files live in tests/golden/private (never committed)
```

## MCP

The same engine is exposed as an MCP server at `/mcp` (streamable HTTP). It is off until the `MCP_TOKEN` secret is set; clients send `Authorization: Bearer <token>`. Tools: `analyze_part`, `get_assembly_plan`, `get_features`, `get_operation_plan`, `get_tool_plan`, `explain_recommendation`, `add_correction`, `export_links`.

## Deployment

Every push to `main` runs lint and tests in GitHub Actions. Deployment to a private Hugging Face Space (`<hf-user>/machining-planner`, Docker SDK) uses the `Secret_TOKEN` repository secret and runs on every push to `main` (set the repository variable `DEPLOY_HF` to `false` to pause it). Docker Spaces need a Hugging Face PRO account.

## Windows desktop app

Every change to `main` also builds and smoke-tests a Windows installer (`windows-app` workflow). It is uploaded to the private Hugging Face repo `<your HF user>/machining-planner-desktop` (`MachiningPlanner-Setup-latest.exe`, signed-in download) and published as a GitHub release `desktop-<commit>` when the workflow is allowed to create releases; it is also kept 14 days as a run artifact. It installs per user (no admin rights), adds Start-menu and desktop shortcuts, and runs fully offline: embedded Python, OpenCascade and pdftotext are included. The app opens in its own window (Microsoft Edge app mode) and its engine stops when that window is closed; it never stops while an analysis runs. Data and logs: `%LOCALAPPDATA%\MachiningPlanner`.
