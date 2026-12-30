"""Round 5 locks: an approved-takes reply can never lose words (the 1 Dec bug lost the whole course list)."""
import asyncio

import pytest

import app.tts.golden as g
from app.tts.sarvam import SarvamTTSProvider

S1 = "మా దగ్గర ఐదు కోర్సులు ఉన్నాయి అండి: PingFederate, SailPoint ISC, Okta, AD + Entra ID, ఇంకా Saviynt."
S2 = "వీటిలో దేని గురించి చెప్పమంటారు?"


async def _stream(parts):
    for p in parts:
        await asyncio.sleep(0)
        yield p


def _setup(monkeypatch, fail_after=None):
    monkeypatch.setenv("GOLDEN_AUDIO", "true")
    tts = SarvamTTSProvider(api_key="test", model="bulbul:v4-flash", telugu_speaker="kavitha_te_conversation")
    tts.transport = "rest"
    spk = tts.resolve_speaker("te-IN")
    g.GoldenPhrases._loaded = True
    g.GoldenPhrases._squashed[g.GoldenPhrases.voice_key("te-IN", spk)] = {g._squash(S1), g._squash(S2)}
    spoken, live = [], []

    async def fake_synth(self, text, language_code="te-IN", speaker=None, use_cache=True, **kw):
        if fail_after is not None and len(spoken) >= fail_after:
            raise RuntimeError("simulated failure")
        spoken.append(text)
        return b"\x01\x00" * 3200

    async def fake_rest(self, text_stream, language_code="te-IN", speaker=None, cancellation_token=None):
        txt = ""
        async for d in text_stream:
            txt += d
        live.append(txt)
        if False:
            yield None
    monkeypatch.setattr(SarvamTTSProvider, "synthesize_text", fake_synth)
    monkeypatch.setattr(SarvamTTSProvider, "_stream_synthesize_rest", fake_rest)
    return tts, spoken, live


def _run(tts, parts):
    async def go():
        return [c async for c in tts.stream_synthesize(_stream(parts), language_code="te-IN")]
    return asyncio.run(go())


PARTS = ["మా దగ్గర ఐదు ", "కోర్సులు ఉన్నాయి అండి: PingFederate, SailPoint ISC, ", "Okta, AD + Entra ID, ఇంకా Saviynt.",
         " వీటిలో దేని ", "గురించి చెప్పమంటారు?"]


def test_approved_reply_speaks_both_sentences(monkeypatch):
    tts, spoken, live = _setup(monkeypatch)
    frames = _run(tts, PARTS)
    assert spoken == [S1, S2] and not live and len(frames) > 0


def test_failure_at_start_still_speaks_everything(monkeypatch):
    tts, spoken, live = _setup(monkeypatch, fail_after=0)
    _run(tts, PARTS)
    assert "".join(live).replace(" ", "") == (S1 + " " + S2).replace(" ", "")


def test_failure_after_first_sentence_speaks_the_rest(monkeypatch):
    tts, spoken, live = _setup(monkeypatch, fail_after=1)
    _run(tts, PARTS)
    assert spoken == [S1] and S2 in "".join(live) and "PingFederate" not in "".join(live)


def test_non_approved_reply_goes_live_complete(monkeypatch):
    tts, spoken, live = _setup(monkeypatch)
    _run(tts, ["SailPoint ISC కోర్సుకి ", "ఫీజు రెండు లక్షల రూపాయలు అండి."])
    assert live == ["SailPoint ISC కోర్సుకి ఫీజు రెండు లక్షల రూపాయలు అండి."]


def test_names_expected_in_a_sentence():
    prons = [{"word": "SailPoint", "te-IN": "సెయిల్ పాయింట్"}, {"word": "Okta", "te-IN": "ఓక్టా"}, {"word": "Saviynt", "te-IN": "సేవియంట్"}]
    assert [w for w, _ in g._expected_names(S1, prons)] == ["SailPoint", "Okta", "Saviynt"]
