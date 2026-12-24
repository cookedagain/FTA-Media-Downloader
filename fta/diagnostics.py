"""Redacted log export (scrubs tokens, cookies, proxy credentials and usernames)."""
from __future__ import annotations

import re
import time
from pathlib import Path

from . import config

TOKEN_RX = re.compile(
    r"(?i)([?&](?:token|sig|signature|key|api[_-]?key|apikey|auth|password|passwd|"
    r"pwd|session|sessionid|hdnts|expires|policy|refresh_token|cookie)=)([^&\s\"']+)")
COOKIE_RX = re.compile(r"(?i)(\b(?:Cookie|Set-Cookie):\s*).*")
AUTH_HEADER_RX = re.compile(
    r"(?i)(\b(?:Proxy-Authorization|Authorization|X-Api-Key|X-Auth-Token|"
    r"X-Session-Token)\s*:\s*).*")
BEARER_RX = re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]+=*")
USERPATH_RX = re.compile(r"(?i)\b([A-Z]:\\Users\\)[^\\\s\"']+")
PROXY_CRED_RX = re.compile(r"(?i)\b((?:https?|socks5h?|socks4a?)://)[^/@\s]+@")


def redact_text(text: str) -> str:
    s = str(text or "")
    s = TOKEN_RX.sub(r"\1***", s)
    s = COOKIE_RX.sub(r"\1***", s)
    s = AUTH_HEADER_RX.sub(r"\1***", s)
    s = BEARER_RX.sub(r"\1***", s)
    s = USERPATH_RX.sub(r"\1***", s)
    s = PROXY_CRED_RX.sub(r"\1***@", s)
    return s


def export_logs(out_path=None, tail: int = 5000) -> dict:
    src = config.logs_dir() / "fta.log"
    lines = config.tail_lines(src, limit=int(tail or 5000), max_bytes=2_000_000)
    clean = redact_text("\n".join(lines))
    if lines:
        clean += "\n"
    if out_path:
        out = Path(out_path)
    else:
        out = config.logs_dir() / ("fta-redacted-%s.log" % time.strftime("%Y%m%d-%H%M%S"))
    out.parent.mkdir(parents=True, exist_ok=True)
    config.atomic_write_text(out, clean)
    return {"ok": True, "path": str(out), "lines": len(lines),
            "bytes": len(clean.encode("utf-8"))}
