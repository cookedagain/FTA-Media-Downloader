"""10 Play browser-session tokens (10.com.au stores JWTs in localStorage).

Unlike SBS, 10 Play does not keep its sign-in session in cookies. On an explicit
Import click, read the user's own Firefox-family localStorage for 10.com.au and
save only the access/refresh tokens under config/sessions/10play.json. Nothing
is scanned at startup and tokens are sent only to 10.com.au over verified TLS.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import sqlite3
import tempfile
import time
from pathlib import Path

from . import config

_ACCESS_KEY = "tu_accesstoken"
_REFRESH_KEY = "tu_refreshtoken"
_EXPIRES_KEY = "tu_expiresat"
_TOKEN_KEYS = (_ACCESS_KEY, _REFRESH_KEY, _EXPIRES_KEY)


def session_path() -> Path:
    return config.config_dir() / "sessions" / "10play.json"


def load_session() -> dict:
    try:
        data = json.loads(session_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_session(data: dict) -> None:
    path = session_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    keep = {k: str(data.get(k) or "") for k in
            ("accessToken", "refreshToken", "expiresAt")}
    config.atomic_write_json(path, keep)


def session_exists() -> bool:
    data = load_session()
    return bool(data.get("accessToken") or data.get("refreshToken"))


def clear_session() -> None:
    try:
        session_path().unlink()
    except OSError:
        pass


def xnetwork_ten_auth() -> str:
    """The public timestamp header 10.com.au's own web client sends."""
    ts = dt.datetime.now(dt.UTC).strftime("%Y%m%d%H%M%S")
    return base64.b64encode(ts.encode("ascii")).decode("ascii")


def _jwt_expiry(token: str) -> float:
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(part).decode("utf-8"))
        return float(data.get("exp") or 0)
    except Exception:
        return 0.0


def _expiry(data: dict) -> float:
    raw = data.get("expiresAt") or 0
    try:
        value = float(raw)
        # Some browser sessions store milliseconds since the epoch.
        return value / 1000.0 if value > 100000000000 else value
    except (TypeError, ValueError):
        pass
    return _jwt_expiry(str(data.get("accessToken") or ""))


def _refresh(access: str, refresh: str) -> dict:
    from . import net
    headers = {"Content-Type": "application/json",
               "X-Network-Ten-Auth": xnetwork_ten_auth(),
               "Referer": "https://10.com.au/"}
    raw = net.fetch_json(
        "https://10.com.au/api/token/refresh",
        data=json.dumps({"accessToken": access, "refreshToken": refresh}),
        headers=headers, timeout=25, allow_free=False)
    jwt = raw.get("jwt") if isinstance(raw, dict) else {}
    if not isinstance(jwt, dict):
        jwt = {}
    new_access = str(raw.get("accessToken") or jwt.get("accessToken") or "")
    new_refresh = str(raw.get("refreshToken") or jwt.get("refreshToken") or refresh)
    if not new_access:
        raise RuntimeError("10 Play did not return a new access token")
    out = {"accessToken": new_access, "refreshToken": new_refresh,
           "expiresAt": raw.get("expiresAt") or raw.get("expiresIn") or ""}
    if not out["expiresAt"]:
        out["expiresAt"] = str(_jwt_expiry(new_access) or "")
    save_session(out)
    return out


def access_token(force_refresh: bool = False) -> str:
    """A current bearer token, refreshing the saved session when necessary."""
    data = load_session()
    access = str(data.get("accessToken") or "")
    refresh = str(data.get("refreshToken") or "")
    expires = _expiry(data)
    if access and not force_refresh and (not expires or expires > time.time() + 120):
        return access
    if not refresh:
        return "" if force_refresh or expires else access
    try:
        return str(_refresh(access, refresh).get("accessToken") or "")
    except Exception:
        return ""


def _db_values(path: Path) -> dict:
    """Read the token keys from one Firefox localStorage database copy."""
    from . import browsers
    out = {}
    if not path.is_file():
        return out
    with tempfile.TemporaryDirectory(prefix="fta-ten-storage-") as td:
        try:
            copied = browsers._copy_db(path, Path(td))
            con = sqlite3.connect(str(copied))
            try:
                if path.name == "data.sqlite":
                    rows = con.execute(
                        "SELECT key, value FROM data WHERE key IN (?,?,?)",
                        _TOKEN_KEYS).fetchall()
                else:
                    rows = con.execute(
                        "SELECT key, value FROM webappsstore2 "
                        "WHERE key IN (?,?,?) AND originKey LIKE '%10.com.au%'",
                        _TOKEN_KEYS).fetchall()
                for key, value in rows:
                    if isinstance(value, bytes):
                        value = value.decode("utf-8", "replace")
                    out[str(key)] = str(value or "")
            finally:
                con.close()
        except (OSError, sqlite3.Error):
            return {}
    return out


def import_browser_session() -> dict:
    """Explicit-click import of 10 Play's own tokens from Firefox-family profiles."""
    from . import browsers
    candidates = []
    for browser, root in browsers._FIREFOX_ROOTS:
        if not root.is_dir():
            continue
        try:
            profiles = sorted(root.iterdir())
        except OSError:
            continue
        for profile in profiles:
            storage = profile / "storage" / "default"
            for origin in ("https+++10.com.au", "https+++10play.com.au"):
                candidates.append(storage / origin / "ls" / "data.sqlite")
            candidates.append(profile / "webappsstore.sqlite")
    for db in candidates:
        values = _db_values(db)
        access = values.get(_ACCESS_KEY, "")
        refresh = values.get(_REFRESH_KEY, "")
        if not access and not refresh:
            continue
        save_session({"accessToken": access, "refreshToken": refresh,
                      "expiresAt": values.get(_EXPIRES_KEY, "")})
        return {"ok": True, "written": int(bool(access)) + int(bool(refresh)),
                "path": str(session_path()), "service": "10 Play", "session": True}
    return {"ok": False, "session": True,
            "error": "no 10 Play sign-in tokens found in Firefox. Sign in to "
                     "10.com.au in Firefox first, then click Import session again"}
