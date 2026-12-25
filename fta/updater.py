"""Check GitHub Releases for a newer FTA version (best effort, no token)."""
from __future__ import annotations

import json

from . import VERSION

REPO = "cookedagain/FTA-Media-Downloader"
API_URL = "https://api.github.com/repos/%s/releases/latest" % REPO


def version_tuple(v: str) -> tuple:
    nums = []
    for part in str(v or "").strip().lstrip("vV").split("."):
        try:
            nums.append(int(part))
        except ValueError:
            nums.append(0)
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:3])


def is_newer(latest: str, current: str) -> bool:
    return version_tuple(latest) > version_tuple(current)


def check(current: str = "", timeout: int = 12) -> dict:
    cur = current or VERSION
    from . import net
    try:
        raw = net.fetch_text(API_URL, timeout=timeout,
                             headers={"Accept": "application/vnd.github+json"})
        data = json.loads(raw)
    except Exception as ex:
        msg = str(ex)
        status = getattr(ex, "status", None)
        if status == 404 or "404" in msg:
            msg = ("no public release metadata (repository may be private or no "
                   "release published yet)")
        elif status in (403, 429) or "rate limit" in msg.lower():
            msg = "GitHub rate limit reached - try again later"
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False, "error": msg[:160]}
    if not isinstance(data, dict):
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False,
                "error": "release metadata is not a JSON object"}
    tag = str(data.get("tag_name") or data.get("name") or "")
    latest = tag.lstrip("vV")
    if not latest:
        return {"ok": False, "current": cur, "latest": "",
                "update_available": False, "error": "release carries no version tag"}
    assets = []
    raw_assets = data.get("assets")
    if not isinstance(raw_assets, list):
        raw_assets = []
    for a in raw_assets:
        if not isinstance(a, dict):
            continue
        u = str(a.get("browser_download_url") or "")
        if not u.lower().startswith("https://"):
            continue  # never offer a missing or non-HTTPS download link
        try:
            size = int(a.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        assets.append({"name": a.get("name") or "",
                       "url": u,
                       "size": size,
                       "digest": str(a.get("digest") or "")})
    page = str(data.get("html_url") or "")
    if page and not page.lower().startswith("https://"):
        page = ""
    return {
        "ok": True, "current": cur, "latest": latest,
        "update_available": is_newer(latest, cur),
        "url": page,
        "name": str(data.get("name") or ""),
        "notes": str(data.get("body") or "")[:2000],
        "assets": assets,
    }


def verify_asset(path, digest: str) -> dict:
    """Check a downloaded release asset against the GitHub-published SHA-256
    digest ('sha256:<hex>'). Raises ValueError on missing/mismatched digest."""
    import hashlib
    want = str(digest or "").strip().lower()
    if want.startswith("sha256:"):
        want = want.split(":", 1)[1]
    if len(want) != 64 or any(c not in "0123456789abcdef" for c in want):
        raise ValueError("release asset has no usable SHA-256 digest")
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    got = h.hexdigest()
    if got != want:
        raise ValueError("SHA-256 mismatch (got %s, expected %s)" % (got, want))
    return {"ok": True, "sha256": got}
