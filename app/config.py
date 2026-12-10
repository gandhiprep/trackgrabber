"""Settings and paths. Everything personal lives on this Mac only, never in the repo."""
from __future__ import annotations

import json
import os
import secrets
import threading
from pathlib import Path

APP_NAME = "TrackGrabber"
ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = ROOT / "static"

# Personal data (settings, browser logins, Soulseek client) lives outside the repo.
DATA_DIR = Path(os.environ.get("TRACKGRABBER_DATA", Path.home() / "Library" / "Application Support" / APP_NAME))
BROWSER_PROFILE = DATA_DIR / "browser-profile"
SLSKD_DIR = DATA_DIR / "slskd"
SLSKD_INCOMING = DATA_DIR / "soulseek-incoming"
LOG_DIR = DATA_DIR / "logs"
SETTINGS_FILE = DATA_DIR / "settings.json"
STATE_FILE = DATA_DIR / "jobs.json"

DEFAULTS = {
    # Where finished tracks go: <downloads_root>/<playlist name>/
    "downloads_root": str(Path.home() / "Downloads"),
    # Soulseek login (used by the slskd background client)
    "soulseek_username": "",
    "soulseek_password": "",
    # Download gates
    "gate_email": "",
    "gate_comment": "🔥🔥🔥",
    "gate_timeout_seconds": 150,
    # Quality: never go below this bitrate (kbps) for lossy files
    "min_bitrate": 128,
    # Matching
    "library_match_auto": 92,     # >= this: treated as already owned, skipped
    "library_match_review": 78,   # between review and auto: ask you
    "soulseek_auto_accept": 88,   # >= this and length matches: download without asking
    "soulseek_search_timeout": 12,  # seconds per search
    "soulseek_download_timeout": 300,
    "add_owned_tracks_to_playlist": False,
    # Rekordbox
    "rekordbox_db_path": "",       # blank = auto-detect
    # Problem reports and updates via your private GitHub repo (token stays on this Mac)
    "github_token": "",
    "github_repo": "",            # blank = found from the token
    "auto_report": True,          # send a problem report after runs where something went wrong
    "auto_update": True,          # get fixes from GitHub when the app starts
    # Internal
    "slskd_api_key": "",
    "slskd_web_port": 5039,
    "slskd_listen_port": 50300,
    "app_port": 8484,
}

_lock = threading.Lock()


def ensure_dirs() -> None:
    for d in (DATA_DIR, BROWSER_PROFILE, SLSKD_DIR, SLSKD_INCOMING, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load() -> dict:
    ensure_dirs()
    with _lock:
        data = {}
        if SETTINGS_FILE.exists():
            try:
                data = json.loads(SETTINGS_FILE.read_text())
            except json.JSONDecodeError:
                data = {}
        merged = {**DEFAULTS, **data}
        if not merged.get("slskd_api_key"):
            merged["slskd_api_key"] = secrets.token_hex(24)
            _write(merged)
        return merged


def save(updates: dict) -> dict:
    current = load()
    for k, v in updates.items():
        if k not in DEFAULTS:
            continue
        kind = type(DEFAULTS[k])
        if kind is bool:
            v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
        elif kind is int:
            v = int(v)
        else:
            v = str(v)
        current[k] = v
    with _lock:
        _write(current)
    return current


def _write(data: dict) -> None:
    SETTINGS_FILE.write_text(json.dumps(data, indent=2))
    try:
        os.chmod(SETTINGS_FILE, 0o600)
    except OSError:
        pass


def public_view(settings: dict) -> dict:
    """Settings safe to send to the web page (no passwords or keys)."""
    out = {k: v for k, v in settings.items() if k not in ("soulseek_password", "slskd_api_key", "github_token")}
    out["soulseek_password_set"] = bool(settings.get("soulseek_password"))
    out["github_token_set"] = bool(settings.get("github_token"))
    return out
