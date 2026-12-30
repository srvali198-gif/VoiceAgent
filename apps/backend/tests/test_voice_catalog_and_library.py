import pytest
from app.services.voice_catalog import (
    get_voice_catalog,
    get_voice_by_id,
    is_valid_voice_id,
    SARVAM_BULBUL_V3_VOICES,
    SARVAM_VOICES_BY_ID,
)


def test_voice_catalog_has_all_37_personas():
    catalog = get_voice_catalog(current_voice_id="ishita")
    assert len(catalog) == 37
    assert len(SARVAM_BULBUL_V3_VOICES) == 37
    ids = [v["id"] for v in catalog]
    assert "ishita" in ids
    assert "neha" in ids
    assert "pooja" in ids
    assert "shubh" in ids
    assert "aditya" in ids
    assert "ritu" in ids


def test_voice_catalog_active_flag():
    catalog_ishita = get_voice_catalog(current_voice_id="ishita")
    ishita_entry = next(v for v in catalog_ishita if v["id"] == "ishita")
    assert ishita_entry["is_active"] is True

    catalog_pooja = get_voice_catalog(current_voice_id="pooja")
    pooja_entry = next(v for v in catalog_pooja if v["id"] == "pooja")
    assert pooja_entry["is_active"] is True
    ishita_in_pooja = next(v for v in catalog_pooja if v["id"] == "ishita")
    assert ishita_in_pooja["is_active"] is False


def test_is_valid_voice_id():
    assert is_valid_voice_id("ishita") is True
    assert is_valid_voice_id("shubh") is True
    assert is_valid_voice_id("pooja") is True
    assert is_valid_voice_id("nonexistent_voice_xyz") is False


def test_get_voice_by_id():
    v = get_voice_by_id("ishita")
    assert v is not None
    assert v["name"] == "Ishita"
    assert v["gender"] == "Female"
    assert v["model"] == "bulbul:v3"
