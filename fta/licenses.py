"""License endpoint map for protected services.

Some services keep their license endpoint in a fixed place; others hand it out
per title (ThreeNow returns it in the player JSON and the resolver puts it in
the plan). For fixed endpoints, add one row to fta/data/licenses.json:

  {"my-service": {"url": "https://example.com/license/{content_id}",
                  "headers": {"X-Token": "..."},
                  "note": "optional"}}

{content_id} is replaced with the plan's content id (plan.extra["content_id"]).
A user-editable copy lives at config/licenses.json and overrides/extends the
built-in table. plan.extra["license_url"] always wins over this map.
"""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import quote

from . import config

BUILTIN_FILE = Path(__file__).resolve().parent / "data" / "licenses.json"


def _load(path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def user_file():
    return config.config_dir() / "licenses.json"


def load_map() -> dict:
    merged = {}
    merged.update(_load(BUILTIN_FILE))
    merged.update(_load(user_file()))
    return merged


def save_user(row: dict):
    with config.STATE_LOCK:
        data = _load(user_file())
        data.update(row)
        config.atomic_write_text(user_file(), json.dumps(data, indent=1))


def remove_user(service_id: str) -> bool:
    with config.STATE_LOCK:
        data = _load(user_file())
        if service_id in data:
            del data[service_id]
            config.atomic_write_text(user_file(), json.dumps(data, indent=1))
            return True
        return False


def set_entry(service_id: str, url: str, headers: dict | None = None, note: str = ""):
    row = {"url": url, "headers": headers or {}, "note": note}
    save_user({service_id: row})
    return row


def learn(service_id: str, url: str, note: str = ""):
    """Persist a license endpoint discovered at download time (never clobbers
    an existing user entry). Returns True when a new entry was saved."""
    if not service_id or not url:
        return False
    with config.STATE_LOCK:
        data = _load(user_file())
        cur = data.get(service_id)
        if isinstance(cur, dict) and cur.get("url"):
            return False
        set_entry(service_id, url, note=note or "learned from manifest")
    return True


def for_plan(plan) -> dict | None:
    """{url, headers} for a plan without an explicit license_url, else None."""
    extra = getattr(plan, "extra", {}) or {}
    if extra.get("license_url"):
        return None
    sid = getattr(plan, "service", "") or ""
    if not sid:
        return None
    entry = load_map().get(sid)
    if not isinstance(entry, dict) or not entry.get("url"):
        return None
    cid = ""
    cid = str(extra.get("content_id") or extra.get("video_id") or "")
    url = str(entry["url"]).replace("{content_id}", quote(cid, safe=""))
    headers = entry.get("headers") if isinstance(entry.get("headers"), dict) else {}
    return {"url": url, "headers": dict(headers), "note": entry.get("note", "")}
