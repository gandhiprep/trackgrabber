"""Keeps the app up to date from your private GitHub repo (uses the GitHub token from Settings).

start.command runs this before the app starts. If a new version doesn't load, the previous files
are put back, so a bad update can't stop the app from opening.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import requests

from . import config

API = "https://api.github.com"
INSTALLED = config.DATA_DIR / "installed.json"
BACKUP = config.DATA_DIR / "update-backup"
SKIP_TOP = {".venv", ".git", "data", "__pycache__"}


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def installed_sha() -> str:
    try:
        return json.loads(INSTALLED.read_text()).get("sha", "")
    except Exception:
        return ""


def latest(settings: dict) -> tuple[str, str]:
    from .report import GitHub
    repo = GitHub(settings).repo()
    r = requests.get(f"{API}/repos/{repo}/commits/HEAD", headers=_headers(settings["github_token"]), timeout=20)
    r.raise_for_status()
    return repo, r.json()["sha"]


def check(settings: dict) -> dict:
    if not settings.get("github_token"):
        return {"available": False, "current": installed_sha()[:7]}
    try:
        _, sha = latest(settings)
        return {"available": sha != installed_sha(), "current": installed_sha()[:7], "latest": sha[:7]}
    except Exception as ex:
        return {"available": False, "current": installed_sha()[:7], "error": str(ex)}


def _code_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()
            and p.relative_to(root).parts[0] not in SKIP_TOP and "__pycache__" not in p.parts
            and p.suffix != ".zip"]


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else ""


def _loads_ok(root: Path) -> bool:
    py = root / ".venv" / "bin" / "python"
    r = subprocess.run([str(py if py.exists() else sys.executable), "-c", "import app.main, app.pipeline"],
                       cwd=root, capture_output=True, timeout=180)
    if r.returncode:
        print(r.stderr.decode(errors="replace")[-2000:])
    return r.returncode == 0


def _design_reviewed(z: zipfile.ZipFile) -> bool:
    """Runs the new version's own check that someone reviewed its screens (design-review/README.md)."""
    with tempfile.TemporaryDirectory() as tmp:
        z.extractall(tmp)
        top = next(p for p in Path(tmp).iterdir() if p.is_dir())
        r = subprocess.run([sys.executable, "scripts/design_review.py", "check"], cwd=top, capture_output=True, timeout=60)
    if r.returncode:
        print((r.stdout + r.stderr).decode(errors="replace")[-2000:])
    return r.returncode == 0


def _install_requirements(root: Path) -> None:
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    subprocess.run([uv, "pip", "install", "--python", str(root / ".venv" / "bin" / "python"),
                    "-r", str(root / "requirements.txt")], cwd=root, timeout=900)


def update(settings: dict, root: Path = config.ROOT) -> str:
    repo, sha = latest(settings)
    if sha == installed_sha():
        return "Up to date"
    r = requests.get(f"{API}/repos/{repo}/zipball/{sha}", headers=_headers(settings["github_token"]), timeout=180)
    r.raise_for_status()
    z = zipfile.ZipFile(io.BytesIO(r.content))

    if not _design_reviewed(z):
        return f"Update {sha[:7]} hasn't had its design review yet, so the current version was kept"

    # back up the current code
    shutil.rmtree(BACKUP, ignore_errors=True)
    for p in _code_files(root):
        dest = BACKUP / p.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    req_before = _digest(root / "requirements.txt")

    for info in z.infolist():
        rel = info.filename.split("/", 1)[1] if "/" in info.filename else ""
        if not rel or info.is_dir() or rel.split("/")[0] in SKIP_TOP:
            continue
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".updating")
        tmp.write_bytes(z.read(info))
        mode = (info.external_attr >> 16) & 0o777
        if mode:
            os.chmod(tmp, mode)
        elif dest.suffix == ".command":
            os.chmod(tmp, 0o755)
        os.replace(tmp, dest)  # new file, so a running script keeps reading its old copy

    if _digest(root / "requirements.txt") != req_before:
        _install_requirements(root)

    if not _loads_ok(root):
        for p in _code_files(BACKUP):
            dest = root / p.relative_to(BACKUP)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest)
        return f"Update {sha[:7]} didn't load, so the previous version was kept"
    INSTALLED.write_text(json.dumps({"sha": sha, "repo": repo, "at": time.time()}))
    return f"Updated to {sha[:7]}"


def main() -> None:
    s = config.load()
    if not s.get("github_token") or not s.get("auto_update"):
        return
    try:
        print("Checking for updates...", update(s), flush=True)
    except Exception as ex:
        print(f"Update check skipped: {ex}", flush=True)


if __name__ == "__main__":
    main()
