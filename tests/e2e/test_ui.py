"""Browser test: upload a synthetic part, pick a material, hover a hole, read its diameter."""
import socket
import threading
import time

import pytest
import uvicorn

pw = pytest.importorskip("playwright.sync_api")
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(120)]


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(scope="module")
def server():
    from mplanner.api import create_app
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True


def test_upload_and_hover(server, part_thru_hole):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium unavailable: {e}")
        page = browser.new_page(viewport={"width": 1300, "height": 800})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server)
        page.wait_for_function("document.querySelectorAll('#fMat option').length > 5")
        page.set_input_files("#fModel", str(part_thru_hole))
        page.select_option("#fMat", "P.1.2")
        page.click("#form button[type=submit]")
        page.wait_for_selector("#app.on", timeout=60000)
        assert "P.1.2" in page.inner_text("#matBadge")
        # tooling present
        page.click(".tabs button[data-tab=tools]")
        assert page.locator("#list .item").count() >= 1
        # hover the hole: find screen point of a cylinder face via the app's own data
        page.click(".tabs button[data-tab=feat]")
        page.locator("#list .item", has_text="Ø3.30").first.click()
        page.wait_for_timeout(900)
        assert not page.is_hidden("#card")
        assert "3.3" in page.inner_text("#card")
        assert not errors, errors
        browser.close()


def test_dynamic_tab_and_downloads(server, part_deep_slot):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium unavailable: {e}")
        page = browser.new_page(viewport={"width": 1300, "height": 800}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server)
        page.wait_for_function("document.querySelectorAll('#fMat option').length > 5")
        page.set_input_files("#fModel", str(part_deep_slot))
        page.select_option("#fMat", "P.1.2")
        page.click("#form button[type=submit]")
        page.wait_for_selector("#app.on", timeout=60000)
        page.click(".tabs button[data-tab=dyn]")
        assert "Dynamic (1)" in page.inner_text(".tabs button[data-tab=dyn]")
        page.locator("#list .item").first.click()
        card = page.inner_text("#card")
        assert "Dynamic milling" in card and "CCR UNI" in card and "Conventional" in card
        url = page.url
        for btn, ext in (("#bXls", ".xlsx"), ("#bOff", ".html")):
            with page.expect_download(timeout=30000) as d:
                page.click(btn)
            assert d.value.suggested_filename.endswith(ext)
            assert page.url == url and page.is_visible("#app.on")   # planner stays on screen
        page.screenshot(path="/tmp/dyn.png")
        assert not errors, errors
        browser.close()


def test_cam_tab_generate_view_and_download(server, part_deep_slot, monkeypatch):
    import httpx

    from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
    from mplanner import ctdata
    monkeypatch.setattr(ctdata, "fetch_toolfinder", lambda *a, **k: ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML))
    assert httpx.post(server + "/api/admin/data/toolfinder", timeout=30).status_code == 200
    assert httpx.post(server + "/api/admin/data/guide", files={"file": ("g.html", GUIDE_HTML.encode())}, timeout=30).status_code == 200
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium unavailable: {e}")
        page = browser.new_page(viewport={"width": 1360, "height": 820}, accept_downloads=True)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server)
        page.wait_for_function("document.querySelectorAll('#fMat option').length > 5")
        page.set_input_files("#fModel", str(part_deep_slot))
        page.select_option("#fMat", "P.1.2")
        page.click("#form button[type=submit]")
        page.wait_for_selector("#app.on", timeout=60000)
        page.click(".tabs button[data-tab=cam]")
        page.wait_for_selector("#camGo")
        page.click("#camGo")
        page.wait_for_selector(".camsum", timeout=60000)
        assert "operations programmed" in page.inner_text(".camsum")
        page.locator("#list .item").first.click()
        page.wait_for_selector("#opform")
        page.wait_for_function("window.__camLines !== undefined || true")
        assert page.evaluate("document.querySelector('#card').innerText").count("Vc") >= 1
        if page.is_visible("#simBtn"):
            page.click("#simBtn")
            page.wait_for_timeout(800)
        page.screenshot(path="/tmp/cam_ui.png")
        with page.expect_download(timeout=30000) as d:
            page.click("#camZip")
        assert d.value.suggested_filename.endswith(".zip")
        import zipfile
        with zipfile.ZipFile(d.value.path()) as z:                      # the full program ends with M30
            assert all("M30" in z.read(n).decode() for n in z.namelist() if n.endswith(".nc"))
        page.click("[data-prog]")
        page.wait_for_selector("pre.nc")
        assert page.inner_text("pre.nc").startswith("%")
        page.screenshot(path="/tmp/cam_prog.png")
        # stock simulation overlay, chip-load colouring, Fusion script
        page.click(".tabs button[data-tab=cam]")
        page.wait_for_selector("[data-stock]")
        assert "cycle" in page.inner_text(".camsum").lower()
        page.click("[data-stock]")
        page.wait_for_function("document.querySelector('#card') && document.querySelector('#card').innerText.includes('simulated stock')")
        assert "Gouges" in page.inner_text("#card")
        page.click("#camAll")
        page.click("#camColor")
        page.wait_for_selector(".legend")
        page.wait_for_timeout(400)
        page.screenshot(path="/tmp/cam_stock.png")
        with page.expect_download(timeout=30000) as d:
            page.click("#camFusion")
        assert d.value.suggested_filename.endswith(".py")
        assert not errors, errors
        browser.close()


def test_assembly_explode_select_open_and_back(server, asm_fixture, tmp_path):
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium unavailable: {e}")
        page = browser.new_page(viewport={"width": 1300, "height": 800})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server)
        page.wait_for_function("document.querySelectorAll('#fMat option').length > 5")
        page.set_input_files("#fModel", str(asm_fixture))
        page.select_option("#fMat", "P.2.2")
        page.click("#form button[type=submit]")
        page.wait_for_selector("#app.on", timeout=60000)
        assert page.is_visible("#tabAsm") and page.is_visible("#asmBar")
        assert "assembly" in page.inner_text("#partMeta")
        page.wait_for_timeout(2500)
        assert not errors, errors
        assert page.eval_on_selector('#explode', 'e => e.value') == '100'
        txt = page.inner_text("#list")
        assert "Base plate" in txt and "Clamp block" in txt and "ISO 8734 dowel pin 6x20 × 2" in txt
        assert "Purchased standard part" in txt
        page.screenshot(path=str(tmp_path / "asm.png"))
        # reorder: move the clamp up
        page.locator("[data-mv='-1'][data-cid='C2']").click()
        page.wait_for_timeout(800)
        assert 'Clamp' in page.inner_text('#list .asmrow .item .t >> nth=0'), (page.inner_text('#list')[:400], page.inner_text('#toast'))
        # select the base plate and open it
        page.locator("#list .item", has_text="Base plate").first.click()
        assert "Open this part" in page.inner_text("#card")
        page.locator("#card [data-open]").click()
        page.wait_for_function("document.querySelector('#partMeta').textContent.includes('Base plate')", timeout=30000)
        assert page.is_visible("#bAsmBack") and not page.is_visible("#asmCtl")
        page.click(".tabs button[data-tab=tools]")
        assert page.locator("#list .item").count() >= 1
        page.click("#bAsmBack")
        page.wait_for_function("document.querySelector('#partMeta').textContent.includes('assembly')", timeout=30000)
        page.locator("#bAsmTog").click()
        page.wait_for_function("+document.querySelector('#explode').value === 0", timeout=5000)
        assert not errors, errors
        browser.close()


@pytest.mark.timeout(420)
def test_toolpass_simulation_from_the_feature_card(server, part_toolpass, monkeypatch):
    import httpx

    from ctfixtures import DRILL_HTML, ENDMILL_HTML, GUIDE_HTML
    from mplanner import ctdata
    monkeypatch.setattr(ctdata, "fetch_toolfinder", lambda *a, **k: ctdata.parse_toolfinder(DRILL_HTML, ENDMILL_HTML))
    assert httpx.post(server + "/api/admin/data/toolfinder", timeout=30).status_code == 200
    assert httpx.post(server + "/api/admin/data/guide", files={"file": ("g.html", GUIDE_HTML.encode())}, timeout=30).status_code == 200
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium unavailable: {e}")
        page = browser.new_page(viewport={"width": 1360, "height": 820})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server)
        page.wait_for_function("document.querySelectorAll('#fMat option').length > 5")
        page.set_input_files("#fModel", str(part_toolpass))
        page.select_option("#fMat", "P.1.2")
        page.click("#form button[type=submit]")
        page.wait_for_selector("#app.on", timeout=60000)
        page.evaluate("select('f:FL1', false)")
        page.wait_for_selector("#tpGo")
        page.click("#tpGo")
        page.wait_for_selector("#tpBox a[href$='/page']", timeout=360000)
        box = page.inner_text("#tpBox")
        assert "programs verified" in box and "MPa" in box
        sim = browser.new_page(viewport={"width": 1360, "height": 900})
        sim_err = []
        sim.on("pageerror", lambda e: sim_err.append(str(e)))
        sim.goto(server + page.get_attribute("#tpBox a[href$='/page']", "href"))
        sim.wait_for_function("document.querySelector('canvas') && document.body.innerText.includes('G')", timeout=60000)
        sim.wait_for_timeout(1500)
        assert "could not" not in sim.inner_text("body").lower()
        assert not sim_err, sim_err
        assert not errors, errors
        browser.close()


def test_job_setup_panel_stock_wcs_mcs(server, part_deep_pocket):
    """Stock allowance with a dovetail, axes and origin picked in 3D, register entered, then CAM on that setup."""
    with pw.sync_playwright() as p:
        try:
            browser = p.chromium.launch(args=["--use-gl=swiftshader", "--enable-unsafe-swiftshader"])
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"chromium unavailable: {e}")
        page = browser.new_page(viewport={"width": 1360, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(server)
        page.wait_for_function("document.querySelectorAll('#fMat option').length > 5")
        page.set_input_files("#fModel", str(part_deep_pocket))
        page.select_option("#fMat", "P.1.2")
        page.click("#form button[type=submit]")
        page.wait_for_selector("#app.on", timeout=60000)
        page.click(".tabs button[data-tab=cam]")
        page.wait_for_selector("[data-js='stock.mode']")
        assert "Relative size box" in page.inner_text("#jobSetup")

        def fill(path, v):
            with page.expect_response(lambda r: "/setup" in r.url and r.request.method == "PUT") as w:
                page.fill(f"[data-js='{path}']", str(v))
                page.locator(f"[data-js='{path}']").blur()
            page.wait_for_timeout(120)
            return w.value.status

        def choose(path, v):
            with page.expect_response(lambda r: "/setup" in r.url and r.request.method == "PUT"):
                page.select_option(f"[data-js='{path}']", v)
            page.wait_for_timeout(120)
        choose("stock.offset_mode", "simple")
        assert [fill("stock.sides", 5), fill("stock.top", 3), fill("stock.bottom", 6)] == [200] * 3
        with page.expect_response(lambda r: "/setup" in r.url and r.request.method == "PUT"):
            page.check("[data-js='stock.dovetail.on']")
        page.wait_for_selector("[data-js='stock.dovetail.width']")
        assert "dovetail" in page.inner_text("#jobSetup")
        page.screenshot(path="/tmp/setup_stock.png")
        assert fill("stock.dovetail.width", 3) == 400                       # impossible neck: explained, not saved
        page.wait_for_selector("#jsErr")
        assert "neck" in page.inner_text("#jsErr")
        assert fill("stock.dovetail.width", 24) == 200
        page.click("[data-jspart=wcs]")
        choose("w.orientation", "zx")
        page.click("[data-pick=z]")
        cv = page.locator("canvas").first.bounding_box()
        page.mouse.click(cv["x"] + cv["width"] / 2, cv["y"] + cv["height"] / 2)
        page.wait_for_function("document.querySelector('[data-axis=z]') && document.querySelector('[data-axis=z]').value === 'face'")
        page.wait_for_timeout(500)
        page.screenshot(path="/tmp/setup_wcs.png")
        choose("w.orientation", "auto")
        with page.expect_response(lambda r: "/setup" in r.url and r.request.method == "PUT"):
            page.click("[data-bp='0,0,1']")
        page.wait_for_timeout(200)
        assert "stock box centre, top" in page.inner_text("#jobSetup")
        choose("w.code", "G56")
        page.click("[data-jspart=mcs]")
        assert "G56" in page.inner_text("#jobSetup")
        page.screenshot(path="/tmp/setup_mcs.png")
        page.click("#camGo")
        page.wait_for_selector(".camsum", timeout=90000)
        assert "dovetail" in page.inner_text(".camsum")
        page.click("[data-prog]")
        page.wait_for_selector("pre.nc")
        assert "WCS G56: ORIGIN = STOCK BOX CENTRE, TOP" in page.inner_text("pre.nc")
        page.click("[data-stock]")
        page.wait_for_function("document.querySelector('#card').innerText.includes('simulated stock')")
        page.wait_for_timeout(400)
        page.screenshot(path="/tmp/setup_sim.png")
        assert not errors, errors
        browser.close()
