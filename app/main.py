"""Local web app: http://localhost:8484 (only reachable from this Mac)."""
from __future__ import annotations

import atexit
import logging
import os
import signal
from contextlib import asynccontextmanager
import subprocess
import sys
import threading
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config, report, updater
from .acquire import gates, soulseek
from .libraries import rekordbox
from .sources import soundcloud
from .pipeline import MANAGER

config.ensure_dirs()
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout),
              RotatingFileHandler(config.LOG_DIR / "app.log", maxBytes=2_000_000, backupCount=3)],
)
logging.getLogger("pyrekordbox").setLevel(logging.ERROR)
log = logging.getLogger("trackgrabber")

@asynccontextmanager
async def lifespan(_app):
    _startup()
    yield
    soulseek.SLSKD.stop()


app = FastAPI(title="TrackGrabber", lifespan=lifespan)


class NewJob(BaseModel):
    link: str
    playlist: str = ""


class Answer(BaseModel):
    answer: str | None = None


class Peek(BaseModel):
    link: str


class Note(BaseModel):
    note: str = ""


UPDATE: dict = {}


def _startup() -> None:
    def warm():
        s = config.load()
        if s["soulseek_username"]:
            log.info("slskd: %s", soulseek.SLSKD.start())
        rekordbox.LIBRARY.load(s)
        UPDATE.update(updater.check(s))
    threading.Thread(target=warm, daemon=True).start()


@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


@app.get("/api/state")
def state():
    s = config.load()
    return {
        "jobs": [j.to_dict() for j in sorted(MANAGER.jobs.values(), key=lambda j: -j.created)],
        "settings": config.public_view(s),
        "soulseek": soulseek.SLSKD.status() if s["soulseek_username"] else {"running": False, "state": "no login set"},
        "rekordbox": {
            "running": rekordbox.rekordbox_running(),
            "tracks": len(rekordbox.LIBRARY.tracks),
            "error": rekordbox.LIBRARY.error,
        },
        "version": report.version(),
        "update": UPDATE,
    }


@app.post("/api/peek")
def peek(body: Peek):
    """Quick look at a link to pre-fill the playlist name."""
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
                               "skip_download": True}) as y:
            info = y.extract_info(soundcloud.clean_link(body.link), download=False)
        is_list = info.get("_type") == "playlist" or bool(info.get("entries"))
        return {"playlist": is_list, "title": info.get("title") or "",
                "count": len(info.get("entries") or []) if is_list else 1}
    except Exception as ex:
        raise HTTPException(400, f"Could not read that link: {ex}")


@app.post("/api/jobs")
def new_job(body: NewJob):
    if "soundcloud.com" not in body.link and "on.soundcloud" not in body.link:
        raise HTTPException(400, "Paste a SoundCloud track or playlist link")
    job = MANAGER.start(body.link, body.playlist)
    return {"id": job.id}


@app.post("/api/jobs/{job_id}/tracks/{index}/answer")
def answer(job_id: str, index: int, body: Answer):
    if not MANAGER.answer(job_id, index, body.answer):
        raise HTTPException(404, "Nothing to answer")
    return {"ok": True}


@app.post("/api/jobs/{job_id}/tracks/{index}/skip")
def skip(job_id: str, index: int):
    MANAGER.skip_track(job_id, index)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/rekordbox/skip")
def rb_skip(job_id: str):
    MANAGER.skip_rekordbox(job_id)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/rekordbox/retry")
def rb_retry(job_id: str):
    MANAGER.retry_rekordbox(job_id)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/open")
def open_folder(job_id: str):
    job = MANAGER.jobs.get(job_id)
    if job and job.folder and Path(job.folder).exists():
        subprocess.Popen(["open", job.folder])
    return {"ok": True}


@app.post("/api/settings")
def save_settings(body: dict):
    before = config.load()
    # empty password field in the form means "keep the saved one"
    for secret in ("soulseek_password", "github_token"):
        if not body.get(secret):
            body.pop(secret, None)
    if body.get("github_token"):
        body["github_token"] = body["github_token"].strip()
        body["github_repo"] = ""  # found again from the new token
    s = config.save(body)
    if (s["soulseek_username"], s["soulseek_password"]) != (before["soulseek_username"], before["soulseek_password"]):
        threading.Thread(target=soulseek.SLSKD.restart, daemon=True).start()
    rekordbox.LIBRARY.loaded_at = 0
    return config.public_view(s)


@app.post("/api/jobs/{job_id}/report")
def report_job(job_id: str, body: Note):
    job = MANAGER.jobs.get(job_id)
    if not job:
        raise HTTPException(404, "No such run")
    MANAGER.send_report(job, note=body.note, force=True)
    return {"report": job.report}


@app.post("/api/github/test")
def github_test():
    s = config.load()
    if not s.get("github_token"):
        raise HTTPException(400, "Add a GitHub token first")
    try:
        repo = report.GitHub(s).repo()
    except Exception as ex:
        raise HTTPException(400, f"GitHub didn't accept the token: {ex}")
    UPDATE.update(updater.check(config.load()))
    return {"repo": repo, "update": UPDATE}


@app.post("/api/update")
def update_now():
    busy = [j for j in MANAGER.jobs.values() if j.status not in ("done", "failed")]
    if busy:
        raise HTTPException(409, "Wait for the current runs to finish, then update")
    msg = updater.update(config.load())
    UPDATE.update(updater.check(config.load()))
    if msg.startswith("Updated"):
        def restart():
            import time
            time.sleep(1.0)
            soulseek.SLSKD.stop()
            os.environ["TRACKGRABBER_NO_OPEN"] = "1"
            os.execv(sys.executable, [sys.executable, "-m", "app.main"])
        threading.Thread(target=restart, daemon=True).start()
        msg += ". Restarting…"
    return {"message": msg}


@app.post("/api/connect-accounts")
def connect_accounts():
    threading.Thread(target=gates.open_login_pages, daemon=True).start()
    return {"ok": True}


@app.post("/api/soulseek/restart")
def slsk_restart():
    return {"result": soulseek.SLSKD.restart()}


@app.post("/api/library/reload")
def library_reload():
    rekordbox.LIBRARY.load(config.load(), max_age=0)
    return {"tracks": len(rekordbox.LIBRARY.tracks), "error": rekordbox.LIBRARY.error}


def run() -> None:
    import uvicorn
    # Closing the Terminal window (SIGHUP) or quitting: don't leave the Soulseek client running
    atexit.register(soulseek.SLSKD.stop)

    atexit.register(lambda: log.info("TrackGrabber stopped"))

    def _busy() -> bool:
        return any(j.status not in ("done", "failed") for j in MANAGER.jobs.values())

    def _hangup(*_):
        # The Terminal window was closed. Mid-run, finish the run first (in the background), then quit.
        if not _busy():
            log.info("Terminal window closed: stopping")
            soulseek.SLSKD.stop()
            os._exit(0)
        log.warning("Terminal window closed during a run: finishing the run in the background, then stopping")

        def _finish_then_quit():
            import time
            while _busy():
                time.sleep(10)
            log.info("Run finished after the Terminal window was closed: stopping")
            soulseek.SLSKD.stop()
            os._exit(0)
        threading.Thread(target=_finish_then_quit, daemon=True).start()
    signal.signal(signal.SIGHUP, _hangup)
    for sig in (signal.SIGTERM,):
        signal.signal(sig, lambda s, _f: (log.warning("Stopped by signal %s", s), soulseek.SLSKD.stop(), os._exit(0)))
    port = int(config.load()["app_port"])
    if not os.environ.pop("TRACKGRABBER_NO_OPEN", None):
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    run()
