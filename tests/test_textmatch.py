from app.textmatch import parse_soundcloud, parse, library_score, candidate_score, quality_tier


def test_parse_free_download_remix():
    t = parse_soundcloud("Pitbull - Hotel Room Service (ILYAA Remix)[FREE DOWNLOAD] [TECH HOUSE REMIX]", "ILYAA")
    assert t.artist == "Pitbull"
    assert t.core_title == "hotel room service"
    assert t.remixers == ["ilyaa"]


def test_parse_leet_and_edit():
    t = parse_soundcloud("KAR0L G - BbY W0W (Ebeneezer Tech House Edit) [FREE DOWNLOAD]", "AURX")
    assert t.artists == ["karol g"]
    assert t.core_title == "bby wow"
    assert t.remixers == ["ebeneezer"]


def test_parse_pipe_and_stars():
    t = parse_soundcloud("House | Falamensia & Centric - OHLALA *FREE DOWNLOAD*", "Tech House Music")
    assert t.core_title == "ohlala"
    assert set(t.artists) == {"falamensia", "centric"}
    assert not t.remixers


def test_no_dash_uses_uploader():
    t = parse_soundcloud("Renegade Master (Radio Tech House Underground Dance House Remix Mashup) Free Dl Download", "LUK")
    assert t.artists == ["luk"]
    assert t.core_title == "renegade master"


def test_extended_vs_radio_is_same_song():
    sc = parse_soundcloud("Chris Lake - Turn Off The Lights (Radio Edit)", "Chris Lake")
    lib = parse("Chris Lake", "Turn Off The Lights (Extended Mix)")
    assert library_score(sc, lib) >= 92


def test_different_remix_is_different_song():
    sc = parse_soundcloud("Chris Lake - Turn Off The Lights (Dom Dolla Remix)", "x")
    lib = parse("Chris Lake", "Turn Off The Lights (Extended Mix)")
    assert library_score(sc, lib) < 78
    lib2 = parse("Chris Lake", "Turn Off The Lights - Dom Dolla Remix")
    assert library_score(sc, lib2) >= 92


def test_candidate_scoring():
    sc = parse_soundcloud("Pitbull - Hotel Room Service (ILYAA Remix)[FREE DOWNLOAD]", "ILYAA")
    good, _ = candidate_score(sc, "@@abc\\Music\\Edits\\Pitbull - Hotel Room Service (ILYAA Remix).wav", 204, 203.8)
    orig, _ = candidate_score(sc, "@@abc\\Music\\Pitbull\\05 - Hotel Room Service.mp3", 238, 203.8)
    other, _ = candidate_score(sc, "@@abc\\Music\\Pitbull - Timber.mp3", 204, 203.8)
    assert good >= 88 and max(orig, other) < 75


def test_original_rejects_remix_candidates():
    sc = parse_soundcloud("Falamensia & Centric - OHLALA", "x")
    a, _ = candidate_score(sc, "u\\Falamensia & Centric - OHLALA (Original Mix).flac", 291, 291)
    b, _ = candidate_score(sc, "u\\Falamensia & Centric - OHLALA (Joe Bloggs Remix).flac", 291, 291)
    assert a >= 88 and b < 75


def test_quality_tiers():
    assert quality_tier("wav", None, 16, 128) == 0
    assert quality_tier("flac", None, 16, 128) == 1
    assert quality_tier("mp3", 320, None, 128) == 2
    assert quality_tier("mp3", 128, None, 128) == 5
    assert quality_tier("mp3", 96, None, 128) is None
    assert quality_tier("ogg", 320, None, 128) is None


def test_dash_separated_version():
    n = parse("Drake -Rihanna", "Take - Care- Moojo - Edit")
    assert n.core_title == "take care" and n.remixers == ["moojo"]
    assert parse("Enya", "Orinoco Flow - Nhii Remix").remixers == ["nhii"]
    good, _ = candidate_score(n, "@@a\\Moojo - Take Care (Edit).mp3", 291, 290)
    assert good >= 88
