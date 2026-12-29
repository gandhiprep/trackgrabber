import os

import pytest


@pytest.fixture()
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("TRACKGRABBER_DATA", str(tmp_path))
    import importlib
    from app import config
    from app.acquire import soulseek
    importlib.reload(config)
    importlib.reload(soulseek)
    return tmp_path, config, soulseek


def test_slskd_config_creates_required_folders(data_dir):
    tmp, config, soulseek = data_dir
    config.save({"soulseek_username": "user", "soulseek_password": 'pa"ss'})
    cfg = soulseek.Slskd().write_config()
    text = cfg.read_text()
    # slskd exits at startup if these folders are missing
    assert (config.SLSKD_DIR / "incomplete").is_dir()
    assert config.SLSKD_INCOMING.is_dir()
    assert 'password: "pa\\"ss"' in text
    assert oct(os.stat(cfg).st_mode)[-3:] == "600"


def test_broad_queries():
    from app import textmatch
    from app.acquire import soulseek
    q = soulseek.queries_for(textmatch.parse("Naomi Sharon", "Another Life (Nick Morgan Remix)"))
    assert "another life" in q          # broad title-only search
    assert all(len(x.split()) <= 7 for x in q)
