"""Query layer over the imported CERATIZIT data (filled in by ctdata.DataHub.reload)."""
from __future__ import annotations

TF = None   # Toolfinder catalogue (no prices)
GD = None   # Application Guide engine bundle (sanitised)


def set_data(toolfinder, guide):
    global TF, GD
    TF, GD = toolfinder, guide


def loaded() -> dict:
    return {"toolfinder": TF is not None, "guide": GD is not None}
