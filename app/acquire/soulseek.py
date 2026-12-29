"""Soulseek via slskd (a background Soulseek client with a local web API).

Soulseek QT has no way to be controlled by another program, so the app runs slskd with your
Soulseek account instead. Note: one account can only be logged in once, so Soulseek QT will be
disconnected while this runs (and vice versa).
"""
from __future__ import annotations

import logging
import re
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

from .. import config, textmatch

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ process management

class Slskd:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        # a few searches at once; slskd answers 429 if pushed harder (handled below)
        self.search_lock = threading.Semaphore(3)
        self._lock = threading.Lock()

    @property
    def settings(self) -> dict:
        return config.load()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.settings['slskd_web_port']}/api/v0"

    def _headers(self) -> dict:
        return {"X-API-Key": self.settings["slskd_api_key"]}

    def binary(self) -> Path | None:
        for name in ("slskd", "slskd.exe"):
            p = config.SLSKD_DIR / "bin" / name
            if p.exists():
                return p
        found = shutil.which("slskd")
        return Path(found) if found else None

    def write_config(self) -> Path:
        s = self.settings
        # slskd refuses to start if these folders don't exist yet
        for d in (config.SLSKD_DIR / "incomplete", config.SLSKD_INCOMING, config.SLSKD_DIR / "app"):
            d.mkdir(parents=True, exist_ok=True)
        cfg = config.SLSKD_DIR / "slskd.yml"
        q = lambda v: '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'
        cfg.write_text(f"""# Written by TrackGrabber. Edit settings in the app instead.
directories:
  incomplete: {q(config.SLSKD_DIR / 'incomplete')}
  downloads: {q(config.SLSKD_INCOMING)}
shares:
  directories: []
flags:
  no_version_check: true
web:
  port: {s['slskd_web_port']}
  ip_address: 127.0.0.1
  https:
    disabled: true
  authentication:
    disabled: false
    username: trackgrabber
    password: {q(s['slskd_api_key'][:20])}
    api_keys:
      trackgrabber:
        key: {q(s['slskd_api_key'])}
        role: administrator
        cidr: 127.0.0.1/32,::1/128
soulseek:
  username: {q(s['soulseek_username'])}
  password: {q(s['soulseek_password'])}
  listen_port: {s['slskd_listen_port']}
  description: |
    DJ
""")
        os.chmod(cfg, 0o600)
        return cfg

    def running(self) -> bool:
        try:
            requests.get(f"{self.base}/application", headers=self._headers(), timeout=3)
            return True
        except requests.RequestException:
            return False

    def start(self) -> str:
        with self._lock:
            s = self.settings
            if not s["soulseek_username"] or not s["soulseek_password"]:
                return "Soulseek login not set (Settings)"
            if self.running():
                return "running"
            exe = self.binary()
            if not exe:
                return "slskd is not installed (run setup again)"
            cfg = self.write_config()
            self._kill_strays(exe)
            self._mac_prepare(exe)
            log_path = config.LOG_DIR / "slskd.log"
            start_at = log_path.stat().st_size if log_path.exists() else 0
            log_f = open(log_path, "ab")
            self.proc = subprocess.Popen(
                [str(exe), "--app-dir", str(config.SLSKD_DIR / "app"), "--config", str(cfg), "--no-logo"],
                stdout=log_f, stderr=subprocess.STDOUT, cwd=str(config.SLSKD_DIR),
                start_new_session=True,  # its own session: closing the Terminal window must not kill it
            )
            for _ in range(60):
                if self.running():
                    return "started"
                if self.proc.poll() is not None:
                    tail = log_path.read_bytes()[start_at:].decode(errors="replace").strip().splitlines()[-15:]
                    log.error("slskd exited (code %s):\n%s", self.proc.returncode, "\n".join(tail))
                    why = next((l for l in reversed(tail) if re.search(r"error|invalid|fail|denied|in use", l, re.I)), "")
                    return f"slskd exited: {why.strip()[:200] or 'see logs/slskd.log'}"
                time.sleep(1)
            return "slskd did not start in time"

    @staticmethod
    def _mac_prepare(exe: Path) -> None:
        """macOS: clear the downloaded-file flag and make sure the program is signed (Apple Silicon
        refuses to run unsigned programs)."""
        if sys.platform != "darwin":
            return
        try:
            subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(exe.parent)], capture_output=True, timeout=20)
            if subprocess.run(["codesign", "-v", str(exe)], capture_output=True, timeout=20).returncode != 0:
                subprocess.run(["codesign", "--force", "--sign", "-", str(exe)], capture_output=True, timeout=60)
                log.info("slskd: added a local signature")
        except Exception as ex:
            log.info("slskd prepare skipped: %s", ex)

    def _kill_strays(self, exe: Path) -> None:
        """A slskd left over from an earlier run (e.g. the app was force-quit) blocks the port."""
        try:
            subprocess.run(["pkill", "-f", str(exe)], capture_output=True, timeout=10)
            time.sleep(1)
        except Exception:
            pass

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def restart(self) -> str:
        self.stop()
        return self.start()

    def status(self) -> dict:
        try:
            r = requests.get(f"{self.base}/server", headers=self._headers(), timeout=3)
            d = r.json()
            return {"running": True, "connected": bool(d.get("isConnected")), "logged_in": bool(d.get("isLoggedIn")),
                    "state": d.get("state")}
        except Exception:
            return {"running": False, "connected": False, "logged_in": False, "state": "not running"}

    def reconnect_soon(self) -> None:
        """Restart the client at most once a minute while it's offline (many tracks may ask at once)."""
        with self._lock:
            if time.time() - getattr(self, "_last_reconnect", 0) < 60:
                return
            self._last_reconnect = time.time()
        threading.Thread(target=self.restart, daemon=True).start()

    def wait_logged_in(self, seconds: int = 30) -> bool:
        end = time.time() + seconds
        while time.time() < end:
            if self.status().get("logged_in"):
                return True
            time.sleep(1)
        return False

    # -------------------------------------------------------------- API

    def search(self, text: str, timeout_s: int) -> list[dict]:
        """Run one Soulseek search, return a flat list of files with peer info."""
        sid = str(uuid.uuid4())
        with self.search_lock:
            for attempt in range(5):
                r = requests.post(f"{self.base}/searches", headers=self._headers(), timeout=15, json={
                    "id": sid, "searchText": text, "searchTimeout": timeout_s * 1000,
                    "responseLimit": 200, "fileLimit": 5000, "filterResponses": True,
                    "minimumResponseFileCount": 1, "maximumPeerQueueLength": 1000000,
                })
                if r.status_code == 429:
                    time.sleep(1)
                    continue
                r.raise_for_status()
                break
        end = time.time() + timeout_s + 10
        while time.time() < end:
            time.sleep(1.5)
            st = requests.get(f"{self.base}/searches/{sid}", headers=self._headers(), timeout=10).json()
            if st.get("isComplete") or "Completed" in str(st.get("state")):
                break
        resp = requests.get(f"{self.base}/searches/{sid}/responses", headers=self._headers(), timeout=20).json()
        try:
            requests.delete(f"{self.base}/searches/{sid}", headers=self._headers(), timeout=5)
        except requests.RequestException:
            pass
        files = []
        for peer in resp or []:
            for f in peer.get("files") or []:
                files.append({
                    "username": peer.get("username"),
                    "free_slot": bool(peer.get("hasFreeUploadSlot")),
                    "queue": peer.get("queueLength") or 0,
                    "speed": peer.get("uploadSpeed") or 0,
                    "filename": f.get("filename") or "",
                    "size": f.get("size") or 0,
                    "ext": (f.get("extension") or Path((f.get("filename") or "").replace("\\", "/")).suffix).lstrip(".").lower(),
                    "bitrate": f.get("bitRate"),
                    "bit_depth": f.get("bitDepth"),
                    "sample_rate": f.get("sampleRate"),
                    "length": f.get("length"),
                })
        return files

    def download(self, cand: dict, timeout_s: int, progress: Callable[[str], None]) -> Path | None:
        user = cand["username"]
        r = requests.post(f"{self.base}/transfers/downloads/{requests.utils.quote(user, safe='')}",
                          headers=self._headers(), timeout=30,
                          json=[{"filename": cand["filename"], "size": cand["size"]}])
        if r.status_code >= 300:
            progress(f"peer refused: {r.text[:100]}")
            return None
        started = time.time()
        last_pct = -1
        while time.time() - started < timeout_s:
            time.sleep(2)
            t = self._find_transfer(user, cand["filename"])
            if not t:
                continue
            state = str(t.get("state") or "")
            if "Succeeded" in state:
                return self._local_file(cand["filename"], started)
            if "Completed" in state:  # Errored / Rejected / TimedOut / Cancelled
                progress(f"transfer {state.split(',')[-1].strip().lower()}")
                return None
            pct = int(t.get("percentComplete") or 0)
            if pct != last_pct and pct > 0:
                progress(f"downloading {pct}% from {user}")
                last_pct = pct
            elif "Queued" in state:
                pos = t.get("placeInQueue")
                progress(f"queued at {user}" + (f" (#{pos})" if pos else ""))
                if time.time() - started > min(120, timeout_s / 2) and pct == 0:
                    progress("queue too long, trying another peer")
                    self._cancel(user, t.get("id"))
                    return None
        t = self._find_transfer(user, cand["filename"])
        if t:
            self._cancel(user, t.get("id"))
        progress("timed out")
        return None

    def _find_transfer(self, user: str, filename: str) -> dict | None:
        r = requests.get(f"{self.base}/transfers/downloads/{requests.utils.quote(user, safe='')}",
                         headers=self._headers(), timeout=10)
        if r.status_code != 200:
            return None
        for d in r.json().get("directories") or []:
            for f in d.get("files") or []:
                if f.get("filename") == filename:
                    return f
        return None

    def _cancel(self, user: str, tid: str | None) -> None:
        if not tid:
            return
        try:
            requests.delete(f"{self.base}/transfers/downloads/{requests.utils.quote(user, safe='')}/{tid}",
                            headers=self._headers(), params={"remove": "true"}, timeout=10)
        except requests.RequestException:
            pass

    def _local_file(self, remote: str, since: float) -> Path | None:
        """slskd saves to <incoming>/<remote folder>/<file name> (maybe with a suffix if it existed)."""
        name = remote.replace("\\", "/").split("/")[-1]
        stem, ext = os.path.splitext(name)
        best = None
        for p in config.SLSKD_INCOMING.rglob(f"*{ext}"):
            if p.stem.startswith(stem[:40]) and p.stat().st_mtime >= since - 5:
                if best is None or p.stat().st_mtime > best.stat().st_mtime:
                    best = p
        return best


SLSKD = Slskd()


# ------------------------------------------------------------------ search strategy

STOP_WORDS = {"the", "and", "feat", "ft", "featuring", "remix", "edit", "mix", "original", "extended", "radio",
              "version", "vip", "bootleg", "rework", "flip", "free", "download", "dl", "x", "vs", "with", "of",
              "a", "an", "to", "in", "on", "my", "me", "you", "it", "is", "pt", "part"}


def _keywords(text: str, n: int) -> list[str]:
    """The n most distinctive words (longest first), kept in their original order."""
    words = []
    for w in textmatch.norm(text).split():
        if len(w) > 1 and w not in STOP_WORDS and w not in words:
            words.append(w)
    keep = set(sorted(words, key=len, reverse=True)[:n])
    return [w for w in words if w in keep]


def queries_for(name: textmatch.TrackName) -> list[str]:
    """Broad searches (Soulseek only returns files containing every word searched, so fewer
    words find more). The results are pooled, then judged on title, artist and length."""
    title = _keywords(name.core_title, 3)
    remixer = _keywords(" ".join(name.remixers), 2)
    artist = _keywords(name.artists[0], 2) if name.artists else []
    long_enough = len(title) >= 2 or bool(title and len(title[0]) >= 5)
    out = [
        " ".join(title + remixer) if remixer else "",          # remixes are often named "Title (Remixer Remix)"
        " ".join(title) if long_enough else "",                 # broadest: just the title
        " ".join(artist[:1] + title),                           # artist + title
        " ".join(artist + title + remixer) if remixer else "",  # in case artist and title were swapped on SoundCloud
    ]
    # a raw (not de-leeted) variant when the title used digit-for-letter spelling
    seen, final = set(), []
    for x in out:
        if x and x not in seen:
            seen.add(x)
            final.append(x)
    return final


@dataclass
class Ranked:
    cand: dict
    score: float
    tier: int
    reason: str

    def to_option(self) -> dict:
        c = self.cand
        parts = c["filename"].replace("\\", "/").split("/")
        return {
            "id": f"{c['username']}|{c['filename']}",
            "file": parts[-1],
            "folder": "/".join(parts[-3:-1]),
            "user": c["username"],
            "format": c["ext"].upper(),
            "quality": textmatch.TIER_LABEL.get(self.tier, "?"),
            "bitrate": c.get("bitrate"),
            "length": c.get("length"),
            "size_mb": round((c.get("size") or 0) / 1e6, 1),
            "score": round(self.score),
            "free_slot": c["free_slot"],
            "queue": c["queue"],
            "note": self.reason,
        }


def rank(name: textmatch.TrackName, files: list[dict], sc_seconds: float | None, min_bitrate: int) -> list[Ranked]:
    ranked = []
    seen = set()
    for f in files:
        key = (f["username"], f["filename"])
        if key in seen:
            continue
        seen.add(key)
        tier = textmatch.quality_tier(f["ext"], f.get("bitrate"), f.get("bit_depth"), min_bitrate)
        if tier is None:
            continue
        score, reason = textmatch.candidate_score(name, f["filename"], f.get("length"), sc_seconds)
        if score < 55:
            continue
        ranked.append(Ranked(f, score, tier, reason))
    # Good matches first by quality tier; inside a tier prefer better match, free slot, short queue, speed
    ranked.sort(key=lambda r: (-(r.score >= 80), r.tier, -round(r.score / 5), not r.cand["free_slot"],
                               r.cand["queue"], -r.cand["speed"]))
    return ranked


def auto_pick(ranked: list[Ranked], sc_seconds: float | None, threshold: float) -> list[Ranked]:
    """Candidates safe to download without asking, best first."""
    ok = []
    for r in ranked:
        length = r.cand.get("length")
        length_ok = (length and sc_seconds and abs(length - sc_seconds) <= 6) or (not length and r.score >= 95)
        # title matches and the length is within 3 seconds: the same track, even if the file
        # name leaves out the artist
        same_by_length = ("title matches" in r.reason and "length matches" in r.reason
                          and "remix" not in r.reason)
        if (r.score >= threshold and length_ok) or same_by_length:
            ok.append(r)
    return ok
