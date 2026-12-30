"""Greeting audio survives a restart (disk), and a different voice setting never reuses old audio."""
from types import SimpleNamespace

from app.pipeline import engine as e


def test_save_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(e, "_GREETING_DISK_DIR", str(tmp_path))
    tts = SimpleNamespace(model="bulbul", pace=1.2)
    pcm = b"\x01\x02" * 4000
    assert e._greeting_disk_load("hello:ishita:te-IN", tts) is None
    e._greeting_disk_save("hello:ishita:te-IN", tts, pcm)
    assert e._greeting_disk_load("hello:ishita:te-IN", tts) == pcm


def test_other_settings_do_not_reuse(tmp_path, monkeypatch):
    monkeypatch.setattr(e, "_GREETING_DISK_DIR", str(tmp_path))
    e._greeting_disk_save("hello:ishita:te-IN", SimpleNamespace(pace=1.2), b"\x01" * 8000)
    assert e._greeting_disk_load("hello:ishita:te-IN", SimpleNamespace(pace=1.0)) is None
    assert e._greeting_disk_load("other:ishita:te-IN", SimpleNamespace(pace=1.2)) is None


def test_tiny_files_ignored(tmp_path, monkeypatch):
    monkeypatch.setattr(e, "_GREETING_DISK_DIR", str(tmp_path))
    e._greeting_disk_save("k", SimpleNamespace(), b"\x00" * 10)
    assert e._greeting_disk_load("k", SimpleNamespace()) is None
