"""Round 4 locks: phone numbers in groups, agent's own contact number, unfinished sentences, echo check, approved takes."""
import asyncio
import os

import numpy as np
import pytest

from app.pipeline.engine import SpeechToSpeechEngine, echo_similarity, ends_unfinished
from app.tts.text_normalizer import group_phone_numbers


@pytest.mark.parametrize("raw,spoken", [
    ("call 8179645268 today", "call eight one seven, nine six four, five two six eight today"),
    ("+91 98495 00334", "nine eight four, nine five zero, zero three three four"),
    ("04045903084", "zero four zero, four five nine zero, three zero eight four"),
    ("fee ₹2,00,000", "fee ₹2,00,000"),
    ("balance 1,50,000 rupees", "balance 1,50,000 rupees"),
    ("200000 rupees", "200000 rupees"),
    ("Rs 1500000000", "Rs 1500000000"),
])
def test_phone_numbers_are_grouped_amounts_untouched(raw, spoken):
    assert group_phone_numbers(raw) == spoken


def _eng(custom):
    eng = SpeechToSpeechEngine.__new__(SpeechToSpeechEngine)
    from types import SimpleNamespace
    eng.session = SimpleNamespace(speech_config={"custom_settings": custom})
    return eng


def test_silence_goodbye_uses_the_agents_own_number():
    assert "8179645268" in _eng({"contact_number": "8179645268"})._silence_goodbye("te-IN")
    plain = _eng({})._silence_goodbye("te-IN")
    assert not any(ch.isdigit() for ch in plain) and "కాల్ చేయండి" in plain


@pytest.mark.parametrize("text,unfinished", [("నాకు ఫీజు తెలియాలి అంటే", True), ("PingFederate కానీ", True),
                                             ("I want the fee and", True), ("ఫీజు ఎంత?", False), ("సరే", False),
                                             ("అంటే ఏంటి?", False)])
def test_unfinished_sentence_detected(text, unfinished):
    assert ends_unfinished(text) is unfinished


def _speechy(n, seed):
    rng = np.random.default_rng(seed)
    t = np.arange(n) / 16000.0
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 3 * t + seed)
    return (rng.standard_normal(n) * 0.1 + np.sin(2 * np.pi * (140 + 20 * seed) * t) * 0.2) * env


def test_echo_check_finds_real_echo_and_not_a_caller():
    maya = _speechy(32000, 1).astype(np.float32)            # 2 s of Maya
    delay = 3200                                             # 200 ms echo path
    echo = 0.25 * maya[-3200 - delay:-delay]
    caller = _speechy(3200, 7).astype(np.float32) * 0.6
    assert echo_similarity(echo, maya) > 0.8
    assert echo_similarity(caller, maya) < 0.2
    assert echo_similarity(caller + echo, maya) < 0.5        # caller talking over the echo still counts as caller


def test_approved_take_is_the_smoothest(tmp_path, monkeypatch):
    monkeypatch.setenv("GOLDEN_AUDIO", "true")
    import app.tts.golden as g
    monkeypatch.setattr(g, "GOLDEN_DIR", str(tmp_path))
    g.GoldenPhrases._store.clear(); g.GoldenPhrases._index.clear(); g.GoldenPhrases._squashed.clear()
    g.GoldenPhrases._loaded = True
    tone = (np.sin(2 * np.pi * 200 * np.arange(16000) / 16000) * 8000).astype(np.int16)
    gap = np.zeros(8000, dtype=np.int16)                     # 0.5 s hesitation
    smooth = np.concatenate([tone, tone]).tobytes()
    hesitant = np.concatenate([tone, gap, tone]).tobytes()
    takes = iter([hesitant, smooth, hesitant])

    class FakeTTS:
        def resolve_speaker(self, lang, speaker=None):
            return "spk"

        async def synthesize_text(self, text, language_code="te-IN", speaker=None, use_cache=True):
            return next(takes)

    n = asyncio.run(g.GoldenPhrases.ensure(["మా దగ్గర ఐదు కోర్సులు ఉన్నాయి."], "te-IN", FakeTTS()))
    assert n == 1
    assert g.GoldenPhrases.get(g.GoldenPhrases.spoken("మా దగ్గర ఐదు కోర్సులు ఉన్నాయి.", "te-IN"), "te-IN", "spk") == smooth
    assert g.GoldenPhrases.match_state("మా దగ్గర ఐదు", "te-IN", "spk") == "prefix"
    assert g.GoldenPhrases.match_state("మా దగ్గర ఐదు కోర్సులు ఉన్నాయి. వీటిలో", "te-IN", "spk") == "full"
    assert g.GoldenPhrases.match_state("ఫీజు రెండు లక్షలు", "te-IN", "spk") == "no"
