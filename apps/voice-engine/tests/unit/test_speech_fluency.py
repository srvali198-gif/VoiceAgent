"""Fluent standard voice: whole sentences voiced in one piece, and short forms said as one word in Telugu."""
from app.tts.text_normalizer import SpeechTextNormalizer as N
from app.tts.sarvam import SarvamTTSProvider


def test_short_forms_spelled_with_gaps_by_default(monkeypatch):
    monkeypatch.delenv("TTS_TE_ACRONYM_JOINED", raising=False)
    assert N.normalize_for_speech("మా దగ్గర ISC ఉంది.", "te-IN") == "మా దగ్గర ఐ ఎస్ సి ఉంది."


def test_short_forms_joined_when_switched_on(monkeypatch):
    monkeypatch.setenv("TTS_TE_ACRONYM_JOINED", "true")
    assert N.normalize_for_speech("మా దగ్గర ISC ఉంది.", "te-IN") == "మా దగ్గర ఐఎస్సి ఉంది."
    # English and Hindi are never spelled out
    assert N.normalize_for_speech("We have ISC.", "en-IN") == "We have ISC."


def test_sentence_piece_length_follows_setting(monkeypatch):
    p = SarvamTTSProvider(api_key="k", model="bulbul:v4-flash")
    monkeypatch.delenv("TTS_WS_MAX_CHUNK_LENGTH", raising=False)
    assert p._build_ws_params("te-IN")[2]["max_chunk_length"] == 150
    monkeypatch.setenv("TTS_WS_MAX_CHUNK_LENGTH", "300")
    assert p._build_ws_params("te-IN")[2]["max_chunk_length"] == 300
