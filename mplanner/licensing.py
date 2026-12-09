"""Licence-key access control.

On when the server has an ADMIN_KEY secret; off otherwise (your own desktop copy, tests).

- Each user gets a licence key  MPL-XXXX-XXXX-XXXX-XXXX. Only its SHA-256 hash is stored.
- The owner manages keys on /admin (create, revoke, extend) with the ADMIN_KEY.
- A key sign-in gives a signed, HttpOnly session cookie (12 h). Revoking or expiring a
  licence locks the user out on the next request.
- Records and a usage log live in a JSON store: a private Hugging Face dataset
  (LICENCE_STORE_REPO + LICENCE_STORE_TOKEN) so they survive restarts, or a local file.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import pathlib
import secrets
import threading
import time

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I
MAX_FAILS = 8          # wrong keys per IP ...
FAIL_WINDOW = 900      # ... per 15 minutes
USER_TTL = 12 * 3600
ADMIN_TTL = 2 * 3600
TERMS = ("Machining Planner is proprietary software © Suman Chandra. This licence is personal and "
         "for internal use only. Do not share your key, copy, reverse-engineer or redistribute the "
         "software or its outputs outside your organisation. Uploaded files are analysed in memory "
         "and not stored; your sign-ins and the names of analysed files are logged. Recommendations "
         "must be checked against the current CERATIZIT catalogue before quoting.")


def enabled() -> bool:
    return bool(os.environ.get("ADMIN_KEY"))


def new_key() -> str:
    body = "".join(secrets.choice(ALPHABET) for _ in range(16))
    return "MPL-" + "-".join(body[i:i + 4] for i in range(0, 16, 4))


def _norm(key: str) -> str:
    return "".join(ch for ch in (key or "").upper() if ch.isalnum())


def hash_key(key: str) -> str:
    return hashlib.sha256(_norm(key).encode()).hexdigest()


def _today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# ---------------- stores ----------------
class LocalStore:
    def __init__(self, path):
        self.path = pathlib.Path(path)

    def load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {}

    def save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)


class HubStore:
    """JSON file in a private Hugging Face dataset repo (survives Space restarts and rebuilds)."""

    FILE = "licences.json"

    def __init__(self, repo: str, token: str):
        from huggingface_hub import HfApi
        self.repo, self.api = repo, HfApi(token=token)
        self.api.create_repo(repo, repo_type="dataset", private=True, exist_ok=True)

    def load(self) -> dict:
        try:
            p = self.api.hf_hub_download(self.repo, self.FILE, repo_type="dataset", force_download=True)
        except Exception as e:  # noqa: BLE001 - a new, empty store has no file yet
            if "404" in str(e) or "EntryNotFound" in type(e).__name__:
                return {}
            raise
        return json.loads(pathlib.Path(p).read_text(encoding="utf-8"))

    def save(self, data: dict) -> None:
        self.api.upload_file(path_or_fileobj=json.dumps(data, indent=1).encode(), path_in_repo=self.FILE,
                             repo_id=self.repo, repo_type="dataset", commit_message="licence update")


def default_store():
    repo, token = os.environ.get("LICENCE_STORE_REPO"), os.environ.get("LICENCE_STORE_TOKEN")
    if repo and token:
        return HubStore(repo, token)
    return LocalStore(pathlib.Path(os.environ.get("MPLANNER_DATA", "/tmp/mplanner")) / "licences.json")


# ---------------- registry ----------------
class Registry:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        data = store.load()
        self.records: dict[str, dict] = {r["id"]: r for r in data.get("licences", [])}
        self.usage: list[dict] = data.get("usage", [])
        self.by_hash = {r["key_hash"]: r["id"] for r in self.records.values()}
        self.dirty = False

    def _save(self):
        self.store.save({"licences": list(self.records.values()), "usage": self.usage[-5000:]})
        self.dirty = False

    def flush(self):
        with self.lock:
            if self.dirty:
                self._save()

    def create(self, name: str, email: str = "", days: int | None = 365, note: str = ""):
        key = new_key()
        with self.lock:
            n = 1 + max((int(i[1:]) for i in self.records), default=0)
            rec = {"id": f"L{n:04d}", "name": name.strip(), "email": email.strip(), "note": note.strip(),
                   "key_hash": hash_key(key), "hint": key[-4:], "created": _now_iso(),
                   "expires": (_today() + dt.timedelta(days=int(days))).isoformat() if days else None,
                   "revoked": False, "last_used": None, "uses": 0, "terms_accepted": None}
            self.records[rec["id"]] = rec
            self.by_hash[rec["key_hash"]] = rec["id"]
            self._save()
        return rec, key

    def valid(self, rec: dict | None) -> bool:
        if not rec or rec.get("revoked"):
            return False
        exp = rec.get("expires")
        return not exp or dt.date.fromisoformat(exp) >= _today()

    def verify(self, key: str) -> dict | None:
        rec = self.records.get(self.by_hash.get(hash_key(key), ""))
        return rec if self.valid(rec) else None

    def get_valid(self, lid: str) -> dict | None:
        rec = self.records.get(lid)
        return rec if self.valid(rec) else None

    def revoke(self, lid: str):
        with self.lock:
            self.records[lid]["revoked"] = True
            self._save()

    def restore(self, lid: str):
        with self.lock:
            self.records[lid]["revoked"] = False
            self._save()

    def extend(self, lid: str, days: int):
        with self.lock:
            r = self.records[lid]
            base = max(_today(), dt.date.fromisoformat(r["expires"])) if r.get("expires") else _today()
            r["expires"] = (base + dt.timedelta(days=int(days))).isoformat()
            self._save()

    def touch(self, lid: str, terms: bool = False):
        with self.lock:
            r = self.records[lid]
            r["last_used"] = _now_iso()
            if terms and not r.get("terms_accepted"):
                r["terms_accepted"] = _now_iso()
            self.dirty = True

    def log(self, lid: str, event: str, file: str = "", detail: str = ""):
        with self.lock:
            r = self.records.get(lid, {})
            if event == "analyze" and r:
                r["uses"] = r.get("uses", 0) + 1
                r["last_used"] = _now_iso()
            self.usage.append({"time": _now_iso(), "id": lid, "name": r.get("name", lid),
                               "event": event, "file": file, "detail": detail})
            self.dirty = True

    def public(self) -> list[dict]:
        out = []
        for r in sorted(self.records.values(), key=lambda r: r["id"]):
            row = {k: v for k, v in r.items() if k != "key_hash"}
            row["status"] = "revoked" if r.get("revoked") else ("expired" if not self.valid(r) else "active")
            out.append(row)
        return out


# ---------------- sessions ----------------
class Sessions:
    def __init__(self, secret: str):
        self.key = hashlib.sha256(("mplanner-session:" + secret).encode()).digest()

    def _sig(self, body: bytes) -> str:
        return base64.urlsafe_b64encode(hmac.new(self.key, body, hashlib.sha256).digest()).decode().rstrip("=")

    def issue(self, claims: dict, ttl: int) -> str:
        body = base64.urlsafe_b64encode(json.dumps({**claims, "exp": int(time.time()) + ttl}).encode())
        return body.decode().rstrip("=") + "." + self._sig(body.rstrip(b"="))

    def read(self, token: str | None) -> dict | None:
        try:
            body, sig = (token or "").split(".", 1)
            if not hmac.compare_digest(sig, self._sig(body.encode())):
                return None
            claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
            return claims if claims.get("exp", 0) > time.time() else None
        except Exception:  # noqa: BLE001
            return None


class FailLimiter:
    def __init__(self):
        self.fails: dict[str, list[float]] = {}

    def blocked(self, ip: str) -> bool:
        now = time.time()
        self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < FAIL_WINDOW]
        return len(self.fails[ip]) >= MAX_FAILS

    def fail(self, ip: str):
        self.fails.setdefault(ip, []).append(time.time())
