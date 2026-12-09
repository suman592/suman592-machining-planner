"""Windows reads text files as cp1252 by default; every text read/write must name UTF-8."""
import ast
import pathlib

SRC = pathlib.Path(__file__).resolve().parents[1] / "mplanner"


def _calls():
    for py in SRC.glob("*.py"):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                yield py.name, node


def test_every_text_file_access_names_an_encoding():
    bad = []
    for name, c in _calls():
        fn = c.func
        kws = {k.arg for k in c.keywords}
        if isinstance(fn, ast.Attribute) and fn.attr in ("read_text", "write_text") and "encoding" not in kws:
            bad.append(f"{name}:{c.lineno} {fn.attr}")
        if isinstance(fn, ast.Name) and fn.id == "open":
            mode = c.args[1].value if len(c.args) > 1 and isinstance(c.args[1], ast.Constant) else "r"
            if "b" not in mode and "encoding" not in kws:
                bad.append(f"{name}:{c.lineno} open")
    assert not bad, bad
