"""Build the FTA release zip and its SHA256SUMS.txt.

    python tools/make_release.py [output-folder]

The zip's contents are an explicit list (never a tree sweep): scripts only,
with a git-archive-shaped FTA/ root and directory entries:

  FTA.bat, fta_app.py, requirements.txt, LICENSE   (CORE_FILES)
  fta/ - runtime modules/data named in fta/MANIFEST.txt  (the ship list)

Lean necessary-files-only zip: just the launcher, entry point, dependency
list, GPL license text and the fta runtime package. Deliberately NOT in the
zip: README.md, SECURITY.md, CHANGELOG.md, .gitignore, fta/MANIFEST.txt,
tests/, docs/, tools/ and runtime state (bin/, libs/, config/, data/,
downloads/, logs/). The full source tree stays on GitHub for developers.

The launcher bat is stamped to this version's `rem FTA-bat-version:` marker in
the staged copy, and must be ASCII/CRLF/BOM-free with `@echo off` first.
Output defaults to logs/rel<version digits>/:
FTA-v<VERSION>.zip + SHA256SUMS.txt.
"""
import hashlib
import os
import re
import sys
import tempfile
import zipfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREFIX = "FTA"

CORE_FILES = (
    "FTA.bat",
    "fta_app.py",
    "requirements.txt",
    "LICENSE",
)

BAT_MARKER_RE = re.compile(r"^(rem FTA-bat-version: ).*$", re.M)
# Fixed member timestamp: rebuilding the same source tree must give the same
# zip bytes (and therefore the same SHA-256) instead of hashing the clock.
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)


def _zip_info(name, is_dir=False):
    info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = (0o40755 if is_dir else 0o100644) << 16
    return info


def version_of(src_text):
    m = re.search(r'^VERSION = "([\d.]+)"', src_text, re.M)
    if not m:
        raise RuntimeError("fta/__init__.py carries no VERSION line")
    return m.group(1)


def manifest_modules():
    """Every fta module/data file named in fta/MANIFEST.txt (repo-relative)."""
    with open(os.path.join(BASE, "fta", "MANIFEST.txt"), encoding="utf-8") as f:
        listed = [l.strip().replace("\\", "/") for l in f
                  if l.strip() and not l.strip().startswith("#")]
    return ["fta/" + rel for rel in listed]


def release_files():
    files = list(CORE_FILES) + manifest_modules()
    missing = [f for f in files
               if not os.path.isfile(os.path.join(BASE, f.replace("/", os.sep)))]
    if missing:
        raise RuntimeError("the ship list names files the tree doesn't have: %s" % missing)
    return files


def _zip_dirs_for(files):
    dirs = set()
    for f in files:
        parts = f.split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
    return sorted(dirs)


def _stage_and_stamp(src_rel):
    with open(os.path.join(BASE, src_rel.replace("/", os.sep)), "rb") as f:
        raw = f.read()
    if raw.startswith(b"\xef\xbb\xbf"):
        raise RuntimeError("%s ships with a UTF-8 BOM - cmd can't run its @echo off" % src_rel)
    if src_rel.endswith(".bat"):
        text = raw.decode("ascii")
        if "\n" in text.replace("\r\n", ""):
            raise RuntimeError("%s carries a bare LF - bats need CRLF" % src_rel)
        if not text.startswith("@echo off"):
            raise RuntimeError("%s doesn't start with @echo off" % src_rel)
        if "FTA-bat-version:" in text:
            with open(os.path.join(BASE, "fta", "__init__.py"), "rb") as f:
                version = version_of(f.read().decode("ascii"))
            marker = "rem FTA-bat-version: %s" % version
            if marker not in text:
                text = BAT_MARKER_RE.sub(lambda m: m.group(1) + version, text, count=1)
                raw = text.encode("ascii")
    return raw


def make_release(outdir=None, log=lambda t: None):
    """Build FTA-v<VERSION>.zip + SHA256SUMS.txt -> (zip_path, sums_path)."""
    files = release_files()
    with open(os.path.join(BASE, "fta", "__init__.py"), encoding="utf-8-sig") as f:
        version = version_of(f.read())
    outdir = outdir or os.path.join(BASE, "logs", "rel" + version.replace(".", ""))
    os.makedirs(outdir, exist_ok=True)
    zip_path = os.path.join(outdir, "%s-v%s.zip" % (PREFIX, version))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(_zip_info("%s/" % PREFIX, is_dir=True), b"")
        for d in _zip_dirs_for(files):
            z.writestr(_zip_info("%s/%s/" % (PREFIX, d), is_dir=True), b"")
        for rel in files:
            z.writestr(_zip_info("%s/%s" % (PREFIX, rel)),
                       _stage_and_stamp(rel))
    log("wrote %s (%d files)" % (zip_path, len(files)))
    with open(zip_path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    sums_path = os.path.join(outdir, "SHA256SUMS.txt")
    with open(sums_path, "w", encoding="ascii", newline="\n") as f:
        f.write("%s  %s\n" % (digest, os.path.basename(zip_path)))
    log("wrote %s" % sums_path)
    return zip_path, sums_path


def _expected_members(files):
    expected = {"%s/" % PREFIX}
    for d in _zip_dirs_for(files):
        expected.add("%s/%s/" % (PREFIX, d))
    for f in files:
        expected.add("%s/%s" % (PREFIX, f))
    return expected


def verify_release(zip_path):
    """Extract the zip, check the exact ship list, CRC/SHA-256 checksums,
    compile every script and import every manifest module from the zip."""
    import subprocess
    tmp = tempfile.mkdtemp(prefix="fta-release-verify-")
    try:
        expected = _expected_members(release_files())
        with zipfile.ZipFile(zip_path) as z:
            znames = z.namelist()
            if len(znames) != len(set(znames)):
                dups = sorted({n for n in znames if znames.count(n) > 1})
                print("verify: duplicate zip members:", dups[:10])
                return False
            bad_crc = z.testzip()
            if bad_crc:
                print("verify: corrupt zip member:", bad_crc)
                return False
            names = set(znames)
            extra = sorted(names - expected)
            miss = sorted(expected - names)
            if extra or miss:
                print("verify: member list mismatch; missing:", miss[:20],
                      "extra:", extra[:20])
                return False
            bad = [n for n in znames
                   if n.lower().endswith((".exe", ".dll", ".pyd", ".so"))]
            if bad:
                print("verify: binary files in zip:", bad)
                return False
            z.extractall(tmp)
        # the companion SHA256SUMS.txt must carry this zip's real hash
        sums = os.path.join(os.path.dirname(os.path.abspath(zip_path)),
                            "SHA256SUMS.txt")
        if not os.path.isfile(sums):
            print("verify: missing SHA256SUMS.txt next to",
                  os.path.basename(zip_path))
            return False
        want = None
        with open(sums, encoding="ascii") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) == 2 and parts[1] == os.path.basename(zip_path):
                    want = parts[0].lower()
        if not want:
            print("verify: SHA256SUMS.txt has no entry for",
                  os.path.basename(zip_path))
            return False
        with open(zip_path, "rb") as fh:
            got = hashlib.sha256(fh.read()).hexdigest()
        if got != want:
            print("verify: SHA256SUMS.txt mismatch (got %s, want %s)"
                  % (got, want))
            return False
        app = os.path.join(tmp, "FTA")
        code = (
            "import compileall, importlib, pkgutil, sys\n"
            "app = sys.argv[1]\n"
            "sys.path.insert(0, app)\n"
            "if not compileall.compile_dir(app, quiet=1, force=True):\n"
            "    raise SystemExit('compileall failed')\n"
            "import fta\n"
            "mods = [m.name for m in pkgutil.walk_packages([app + '/fta'], prefix='fta.')]\n"
            "for name in mods:\n"
            "    importlib.import_module(name)\n"
            "from fta import registry\n"
            "print('VERSION', fta.VERSION, 'services', len(registry.all_services()),"
            " 'modules', len(mods))\n"
        )
        env = {**os.environ, "FTA_HOME": os.path.join(tmp, "home"),
               "PYTHONPATH": app}
        p = subprocess.run([sys.executable, "-X", "utf8", "-c", code, app],
                           capture_output=True, text=True, env=env,
                           cwd=app, timeout=120)
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        print("verify:", out.replace("\n", " | ")[:300])
        if err:
            print("verify stderr:", err[:800])
        if p.returncode != 0 or "VERSION " not in out:
            return False
        return True
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    out = argv[0] if argv else None
    zp, sp = make_release(out, print)
    with open(zp, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    print("sha256:", digest)
    ok = verify_release(zp)
    print("verify:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
