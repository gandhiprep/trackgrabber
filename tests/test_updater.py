import io
import shutil
import zipfile
from pathlib import Path

from app import updater

REPO = Path(__file__).resolve().parent.parent


def _app(tmp_path, page=None):
    """A copy of the app files the check reads, zipped the way GitHub sends them."""
    new = tmp_path / "new"
    for d in ("scripts", "design-review", "static"):
        shutil.copytree(REPO / d, new / d, ignore=shutil.ignore_patterns("__pycache__"))
    if page:
        (new / "static/index.html").write_text(page)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in new.rglob("*"):
            if p.is_file():
                z.write(p, "repo-abc/" + p.relative_to(new).as_posix())
    return buf.getvalue()


def _update(monkeypatch, tmp_path, data):
    class Reply:
        content = data

        def raise_for_status(self):
            pass
    root = tmp_path / "installed"
    (root / "static").mkdir(parents=True)
    (root / "static/index.html").write_text("old page")
    monkeypatch.setattr(updater, "latest", lambda s: ("me/repo", "abc1234def"))
    monkeypatch.setattr(updater.requests, "get", lambda *a, **k: Reply())
    monkeypatch.setattr(updater, "BACKUP", tmp_path / "backup")
    monkeypatch.setattr(updater, "INSTALLED", tmp_path / "installed.json")
    monkeypatch.setattr(updater, "_loads_ok", lambda r: True)
    monkeypatch.setattr(updater, "_install_requirements", lambda r: None)
    return updater.update({"github_token": "x"}, root), (root / "static/index.html").read_text()


def test_update_without_a_design_review_is_not_installed(monkeypatch, tmp_path):
    msg, page = _update(monkeypatch, tmp_path, _app(tmp_path, page="<h1>New look nobody reviewed</h1>"))
    assert "design review" in msg
    assert page == "old page"


def test_reviewed_update_is_installed(monkeypatch, tmp_path):
    msg, page = _update(monkeypatch, tmp_path, _app(tmp_path))
    assert msg == "Updated to abc1234"
    assert page == (REPO / "static/index.html").read_text()
