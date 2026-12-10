"""Problem reports, so issues can be triaged and fixed without access to this Mac.

After every run, anything that didn't go to plan (a gate that didn't give a file, a track that
wasn't found, a fallback to the SoundCloud rip, an error) is written up:
  - always locally, in ~/Library/Application Support/TrackGrabber/logs/reports/
  - and, when a GitHub token is set in Settings, as an issue in your TrackGrabber repo
    (screenshots and page copies of stuck gates go to that repo's "reports" branch).
Passwords, keys and your email address are removed first.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

import requests

from . import config
from .models import DONE, FAILED, Job

log = logging.getLogger(__name__)
API = "https://api.github.com"
LABEL = "auto-report"
BRANCH = "reports"
REPORT_DIR = config.LOG_DIR / "reports"
INSTALLED = config.DATA_DIR / "installed.json"
SECRET_KEYS = ("soulseek_password", "slskd_api_key", "github_token", "gate_email")
EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def version() -> str:
    try:
        return json.loads(INSTALLED.read_text()).get("sha", "")[:7] or "unknown"
    except Exception:
        return "unknown"


def scrub(text: str, settings: dict) -> str:
    for k in SECRET_KEYS:
        v = str(settings.get(k) or "")
        if len(v) >= 4:
            text = text.replace(v, "[redacted]")
    text = EMAIL_RX.sub("[email]", text)
    return text.replace(str(Path.home()), "~")


# ---------------------------------------------------------------- what went wrong

def problems(job: Job) -> list[dict]:
    out: list[dict] = []
    if job.status == "failed":
        out.append({"kind": ["link"], "name": job.link, "log": [job.message]})
    for t in job.tracks:
        text = "\n".join(t.log)
        kinds = []
        if t.status == FAILED:
            kinds.append("not found")
        if t.status == DONE and "rip" in t.source.lower():
            kinds.append("ripped")
        # A gate that failed only matters when Soulseek and the rip couldn't make up for it
        if "Opening gate" in text and t.status == FAILED:
            kinds.append("gate")
        if "Error:" in text:
            kinds.append("error")
        if kinds:
            out.append({
                "kind": kinds, "name": f"{t.sc.artist} - {t.sc.title}", "url": t.sc.url,
                "buy_link": t.sc.purchase_url, "duration": t.sc.duration, "status": t.status,
                "source": t.source, "log": t.log,
                "gate_reports": re.findall(r"report: (\S+?\.png)", text),
            })
    if job.rekordbox_message.startswith("Could not write"):
        out.append({"kind": ["rekordbox"], "name": job.playlist, "log": [job.rekordbox_message]})
    return out


def app_log_since(ts: float, max_lines: int = 120) -> list[str]:
    """Warnings and errors from app.log written since the run started."""
    lines: list[str] = []
    f = config.LOG_DIR / "app.log"
    if not f.exists():
        return lines
    keep = False
    for line in f.read_text(errors="replace").splitlines()[-5000:]:
        m = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (\w+) ", line)
        if m:
            when = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
            keep = when >= ts - 2 and m.group(2) in ("WARNING", "ERROR", "CRITICAL")
        if keep:
            lines.append(line)
    return lines[-max_lines:]


def summary(probs: list[dict]) -> str:
    counts: dict[str, int] = {}
    for p in probs:
        for k in p["kind"]:
            counts[k] = counts.get(k, 0) + 1
    return ", ".join(f"{v} {k}" for k, v in counts.items())


def markdown(job: Job, probs: list[dict], settings: dict, note: str, images: dict[str, str]) -> str:
    c: dict[str, int] = {}
    for t in job.tracks:
        c[t.status] = c.get(t.status, 0) + 1
    md = [f"**Link:** {job.link}  ",
          f"**Playlist:** {job.playlist} · **Tracks:** {len(job.tracks)} ({', '.join(f'{k}: {v}' for k, v in c.items())})  ",
          f"**App version:** {version()} · **When:** {time.strftime('%Y-%m-%d %H:%M', time.localtime(job.created))}  ",
          f"**Settings:** min bitrate {settings.get('min_bitrate')}, Soulseek login set: "
          f"{bool(settings.get('soulseek_username'))}, gate email set: {bool(settings.get('gate_email'))}",
          ""]
    if note:
        md += ["### Note from Jai", note, ""]
    if job.rekordbox_message:
        md += [f"**Rekordbox:** {job.rekordbox_message}", ""]
    for p in probs:
        md.append(f"### {p['name']}  ({', '.join(p['kind'])})")
        if p.get("url"):
            md.append(f"SoundCloud: {p['url']}  ")
        if p.get("buy_link"):
            md.append(f"Buy/Free link: {p['buy_link']}  ")
        if p.get("source"):
            md.append(f"Got it from: {p['source']}  ")
        for g in p.get("gate_reports", []):
            name = Path(g).name
            if name in images:
                md.append(f"Gate screenshot: ![{name}]({images[name]})  ")
                html = name[:-4] + ".html"
                if html in images:
                    md.append(f"Gate page copy: {images[html]}  ")
        md += ["```", *p["log"][-60:], "```", ""]
    logs = app_log_since(job.created)
    if logs:
        md += ["<details><summary>App warnings and errors during this run</summary>", "", "```", *logs, "```",
               "</details>"]
    return scrub("\n".join(md), settings)


# ---------------------------------------------------------------- GitHub

class GitHub:
    def __init__(self, settings: dict):
        self.s = settings
        self.h = {"Authorization": f"Bearer {settings['github_token']}", "Accept": "application/vnd.github+json",
                  "X-GitHub-Api-Version": "2022-11-28"}

    def repo(self) -> str:
        if self.s.get("github_repo"):
            return self.s["github_repo"]
        r = requests.get(f"{API}/user/repos", headers=self.h, params={"per_page": 100}, timeout=20)
        r.raise_for_status()
        names = [x["full_name"] for x in r.json()]
        pick = next((n for n in names if n.lower().endswith("/trackgrabber")), names[0] if len(names) == 1 else "")
        if not pick:
            raise RuntimeError("couldn't tell which GitHub repo to use: give the token access to the trackgrabber repo")
        config.save({"github_repo": pick})
        self.s["github_repo"] = pick
        return pick

    def _ensure_branch(self, repo: str) -> None:
        if requests.get(f"{API}/repos/{repo}/git/ref/heads/{BRANCH}", headers=self.h, timeout=20).ok:
            return
        default = requests.get(f"{API}/repos/{repo}", headers=self.h, timeout=20).json()["default_branch"]
        sha = requests.get(f"{API}/repos/{repo}/git/ref/heads/{default}", headers=self.h, timeout=20).json()["object"]["sha"]
        requests.post(f"{API}/repos/{repo}/git/refs", headers=self.h, timeout=20,
                      json={"ref": f"refs/heads/{BRANCH}", "sha": sha}).raise_for_status()

    def upload(self, repo: str, path: str, data: bytes) -> str:
        r = requests.put(f"{API}/repos/{repo}/contents/{path}", headers=self.h, timeout=60, json={
            "message": f"report file {path}", "branch": BRANCH, "content": base64.b64encode(data).decode()})
        r.raise_for_status()
        return f"https://github.com/{repo}/blob/{BRANCH}/{path}?raw=true"

    def issue(self, title: str, body: str) -> str:
        repo = self.repo()
        requests.post(f"{API}/repos/{repo}/labels", headers=self.h, timeout=20,
                      json={"name": LABEL, "color": "d93f0b", "description": "Sent by the app after a run"})
        r = requests.post(f"{API}/repos/{repo}/issues", headers=self.h, timeout=30,
                          json={"title": title[:250], "body": body[:65000], "labels": [LABEL]})
        r.raise_for_status()
        return r.json()["html_url"]


# ---------------------------------------------------------------- entry point

def submit(job: Job, note: str = "", force: bool = False) -> str:
    """Write up a run. Returns a short message for the page."""
    settings = config.load()
    probs = problems(job)
    # Rips are listed for context, but on their own they're not worth a report: the track was still got
    serious = [p for p in probs if set(p["kind"]) - {"ripped"}]
    if not serious and not force:
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = REPORT_DIR / f"{stamp}-{job.id}"
    folder.mkdir(parents=True, exist_ok=True)
    files = {}
    for p in probs:
        for g in p.get("gate_reports", []):
            for f in (Path(g), Path(g).with_suffix(".html")):
                if f.exists():
                    files[f.name] = f
                    shutil.copy2(f, folder / f.name)

    title = f"[auto] {job.playlist or job.link}: {summary(probs) or 'report from Jai'}"
    images: dict[str, str] = {}
    gh = None
    if settings.get("github_token") and (settings.get("auto_report") or force):
        gh = GitHub(settings)
        try:
            repo = gh.repo()
            if files:
                gh._ensure_branch(repo)
            for name, f in files.items():
                data = f.read_bytes()
                if f.suffix == ".html":
                    data = scrub(data.decode(errors="replace"), settings).encode()[:900_000]
                images[name] = gh.upload(repo, f"reports/{stamp}-{job.id}/{name}", data)
        except Exception as ex:
            log.warning("report file upload failed: %s", ex)
    body = markdown(job, probs, settings, note, images)
    (folder / "report.md").write_text(f"# {title}\n\n{body}")
    if gh is None:
        return f"Problem report saved in {scrub(str(folder), settings)}"
    try:
        url = gh.issue(title, body)
        log.info("report sent: %s", url)
        return f"Problem report sent: {url}"
    except Exception as ex:
        log.warning("report upload failed: %s", ex)
        return f"Couldn't send the problem report to GitHub ({ex}); saved in {scrub(str(folder), settings)}"
