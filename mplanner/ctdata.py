"""CERATIZIT data layer: Toolfinder catalogue + Application Guide engine bundle.

Sources (owner-controlled, never committed to git):
- Unified Toolfinder (static site): drill and end-mill pages hold `const DATA = [...]` and the
  material→family choice maps. Net prices (field "p") are dropped on import.
- SC End Mill Application Guide MASTER (HTML): `var B = {...}` engine bundle. Only technical
  fields are kept: catalogue Vc/fz grids, Vc envelopes, ISO subgroups, trochoidal and ramp rules,
  family choice charts and a sanitised field library (no notes, machines, prices or competitor
  names).

Storage: a private Hugging Face dataset (DATA_STORE_REPO + LICENCE_STORE_TOKEN) or a local
folder (MPLANNER_DATA/ctdata) for the desktop app.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import threading
import urllib.request

import json5

TOOLFINDER_URL = os.environ.get("TOOLFINDER_URL", "https://unifiedtoolfinderct.netlify.app")
FILES = ("toolfinder.json", "guide.json")


# ---------------- JS literal extraction ----------------
def js_value(src: str, name: str):
    """Value of `const|let|var NAME = <literal>` in a script, parsed as JSON / JSON5."""
    m = re.search(r"(?:const|let|var)\s+" + re.escape(name) + r"\s*=\s*", src)
    if not m:
        return None
    i = m.end()
    if src[i] not in "[{":
        return None
    depth, quote, esc = 0, None, False
    for k in range(i, len(src)):
        c = src[k]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            continue
        if c in "\"'`":
            quote = c
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
            if depth == 0:
                text = src[i:k + 1]
                try:
                    return json.loads(text)
                except ValueError:
                    return json5.loads(text)
    return None


# ---------------- Toolfinder ----------------
DRILL_KEYS = {"n": "art", "d": "dc", "s": "shank", "o": "oal", "lc": "lc", "lu": "lu", "ld": "ld",
              "x": "desc", "tp": "shape", "f": "family", "ik": "coolant"}
MILL_KEYS = {"n": "art", "f": "family", "d": "dc", "a": "apmx", "o": "oal", "s": "shank", "z": "z",
             "x": "desc", "r": "range"}


def _rows(data, keys):
    out = []
    for r in data or []:
        row = {keys[k]: v for k, v in r.items() if k in keys}  # price "p" and anything unknown dropped
        row["art"] = str(row.get("art", ""))
        out.append(row)
    return out


def _choice(m):
    return {k: {t: list(v.get(t, [])) for t in ("firstChoice", "secondChoice", "thirdChoice")}
            for k, v in (m or {}).items()}


def parse_toolfinder(drill_html: str, endmill_html: str, version: dict | None = None) -> dict:
    drills = _rows(js_value(drill_html, "DATA"), DRILL_KEYS)
    mills = _rows(js_value(endmill_html, "DATA"), MILL_KEYS)
    if not drills or not mills:
        raise ValueError("Toolfinder pages did not contain the expected DATA tables.")
    return {
        "source": "Unified Toolfinder", "version": (version or {}).get("app"),
        "build": (version or {}).get("build"), "imported": _now(),
        "drills": drills, "endmills": mills,
        "drill_choice": _choice(js_value(drill_html, "drillMaterialFamilyMap")),
        "drill_modes": js_value(drill_html, "APP_MODE_FAMILIES") or {},
        "endmill_choice": _choice(js_value(endmill_html, "materialFamilyMap")),
    }


def fetch_toolfinder(base: str = TOOLFINDER_URL, timeout: int = 60) -> dict:
    def get(path):
        req = urllib.request.Request(base.rstrip("/") + path, headers={"User-Agent": "machining-planner"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8")
    version = json.loads(get("/version.json"))
    return parse_toolfinder(get("/tools/drill/"), get("/tools/endmill/"), version)


# ---------------- Application Guide ----------------
LIB_KEEP = ("id", "src", "date", "iso", "sub", "mat", "HB", "op", "regime", "fam", "portfolio", "art", "D",
            "z", "Vc", "fz", "ap", "ae", "hm", "aeD", "apD", "cool", "stable", "T", "parts", "verdict", "target")
NUM = ("HB", "D", "z", "Vc", "fz", "ap", "ae", "hm", "aeD", "apD", "T", "parts", "target")


def _num(v):
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _clean_lib(r: dict) -> dict | None:
    cer = r.get("vendor") == "CERATIZIT"
    out = {k: r.get(k) for k in LIB_KEEP}
    for k in NUM:
        out[k] = _num(out.get(k))
    for k, v in list(out.items()):
        if v in ("None", "", "nan"):
            out[k] = None
    out["vendor"] = "CERATIZIT" if cer else "competitor"
    if not cer:  # competitor rows keep only what the ranking needs, never a brand or article
        out.update({"fam": "competitor tool", "portfolio": "competitor", "art": None})
    return out


def parse_guide(html: str) -> dict:
    m = re.search(r"var B = ", html)
    if not m:
        raise ValueError("This file is not an Application Guide MASTER (no engine bundle found).")
    B = js_value(html[m.start():], "B")
    if not isinstance(B, dict) or "cat" not in B or "library" not in B:
        raise ValueError("The Application Guide bundle is incomplete (catalogue or field library missing).")
    model = B.get("model", {})
    return {
        "source": "CERATIZIT SC End Mill Application Guide", "version": model.get("version"),
        "built": model.get("built"), "dataset": model.get("dataset"), "imported": _now(),
        "subs": B.get("subs", {}), "vcenv": B.get("vcenv", {}), "cat": B.get("cat", {}),
        "seriesIndex": B.get("seriesIndex", {}), "famChoice": B.get("famChoice", {}),
        "troch": B.get("troch", {}), "ramp": B.get("ramp", {}), "rampModel": B.get("rampModel", {}),
        "hardRules": B.get("hardRules", {}), "isoAttr": B.get("isoAttr", {}),
        "bandMid": model.get("bandMid", [0.15, 0.35, 0.8]), "dcExp": model.get("dcExp", 0.84),
        "hmIso": model.get("hmIso", {}),
        "mats": [[m[0], m[1], m[2], m[3]] for m in B.get("mats", []) if len(m) >= 4],
        "library": [x for x in (_clean_lib(r) for r in B.get("library", [])) if x],
    }


def _now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------- storage ----------------
class LocalData:
    def __init__(self, root):
        self.root = pathlib.Path(root)

    def get(self, name):
        p = self.root / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def put(self, name, data):
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / (name + ".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.root / name)


class HubData:
    def __init__(self, repo, token):
        from huggingface_hub import HfApi
        self.repo, self.api = repo, HfApi(token=token)
        self.api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)

    def get(self, name):
        try:
            p = self.api.hf_hub_download(self.repo, name, repo_type="dataset", force_download=True)
        except Exception as e:  # noqa: BLE001
            if "404" in str(e) or "EntryNotFound" in type(e).__name__:
                return None
            raise
        return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))

    def put(self, name, data):
        self.api.upload_file(path_or_fileobj=json.dumps(data, separators=(",", ":")).encode(), path_in_repo=name,
                             repo_id=self.repo, repo_type="dataset", commit_message=f"update {name}")


def default_data_store():
    repo, token = os.environ.get("DATA_STORE_REPO"), os.environ.get("LICENCE_STORE_TOKEN")
    if repo and token:
        return HubData(repo, token)
    return LocalData(pathlib.Path(os.environ.get("MPLANNER_DATA", "/tmp/mplanner")) / "ctdata")


class DataHub:
    """Loaded CERATIZIT data with a lock; reload after every import."""

    def __init__(self, store=None):
        self.store = store or default_data_store()
        self.lock = threading.Lock()
        self.toolfinder = self.guide = self.master = None
        self.machines: list = []
        self.reload()

    def reload(self):
        try:
            tf, gd = self.store.get("toolfinder.json"), self.store.get("guide.json")
            ms = self.store.get("master.json")
            mc = self.store.get("machines.json")
        except Exception:  # noqa: BLE001 - a store outage must not stop the planner
            tf = gd = ms = mc = None
        with self.lock:
            self.toolfinder, self.guide, self.master = tf, gd, ms
            self.machines = (mc or {}).get("machines", [])
        from . import camplan, catalog
        camplan.set_custom_machines(self.machines)
        from .master import toolfinder_view
        catalog.set_data(toolfinder_view(ms) if ms else tf, gd)     # the master catalogue supersedes the Toolfinder
        catalog.set_master(ms)

    def status(self) -> dict:
        tf, gd = self.toolfinder, self.guide
        return {
            "toolfinder": tf and {"version": tf.get("version"), "build": tf.get("build"), "imported": tf.get("imported"),
                                  "drills": len(tf["drills"]), "endmills": len(tf["endmills"])},
            "guide": gd and {"version": gd.get("version"), "built": gd.get("built"), "imported": gd.get("imported"),
                             "families": len(gd["cat"]), "field_records": len(gd["library"]),
                             "subgroups": len(gd["subs"])},
            "master": self.master and {"imported": self.master.get("imported"), **{
                k: v for k, v in (self.master.get("quality") or {}).items() if not isinstance(v, (dict, list))}},
            "machines": {"custom": len(self.machines), "ids": [m["id"] for m in self.machines],
                         "names": [m["name"] for m in self.machines]},
        }

    def import_master(self, raw: dict):
        from .master import build
        self.store.put("master.json", build(previous=self.master, **raw))
        self.reload()

    def import_machines(self, rows: list[dict]):
        self.store.put("machines.json", {"imported": _now(), "machines": rows})
        self.reload()

    def import_toolfinder(self, data: dict):
        self.store.put("toolfinder.json", data)
        self.reload()

    def import_guide(self, data: dict):
        self.store.put("guide.json", data)
        self.reload()
