"""Local web app: http://localhost:8484 (only reachable from this Mac)."""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config, gates, rekordbox, soulseek, soundcloud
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

app = FastAPI(title="TrackGrabber")


class NewJob(BaseModel):
    link: str
    playlist: str = ""


class Answer(BaseModel):
    answer: str | None = None


class Peek(BaseModel):
    link: str


@app.on_event("startup")
def _startup() -> None:
    def warm():
        s = config.load()
        if s["soulseek_username"]:
            log.info("slskd: %s", soulseek.SLSKD.start())
        rekordbox.LIBRARY.load(s)
    threading.Thread(target=warm, daemon=True).start()


@app.on_event("shutdown")
def _shutdown() -> None:
    soulseek.SLSKD.stop()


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
    if not body.get("soulseek_password"):
        body.pop("soulseek_password", None)
    s = config.save(body)
    if (s["soulseek_username"], s["soulseek_password"]) != (before["soulseek_username"], before["soulseek_password"]):
        threading.Thread(target=soulseek.SLSKD.restart, daemon=True).start()
    rekordbox.LIBRARY.loaded_at = 0
    return config.public_view(s)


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
    port = int(config.load()["app_port"])
    threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    run()
