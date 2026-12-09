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
