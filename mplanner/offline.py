"""Single-file offline planner: the web app with its data and 3D libraries inlined."""
from __future__ import annotations

import base64
import json
import pathlib

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"


def build_offline(result: dict, mesh: bytes) -> str:
    html = (WEB / "index.html").read_text(encoding="utf-8")
    three = (WEB / "vendor" / "three.min.js").read_text(encoding="utf-8")
    orbit = (WEB / "vendor" / "OrbitControls.js").read_text(encoding="utf-8")
    app = (WEB / "app.js").read_text(encoding="utf-8")
    payload = json.dumps({"result": result, "mesh": base64.b64encode(mesh).decode()}).replace("</", "<\\/")
    html = html.replace('<script src="/static/vendor/three.min.js"></script>', f"<script>{three}</script>")
    html = html.replace('<script src="/static/vendor/OrbitControls.js"></script>', f"<script>{orbit}</script>")
    html = html.replace('<script src="/static/app.js"></script>',
                        f"<script>window.__MPLAN__={payload};</script>\n<script>{app}</script>")
    return html
