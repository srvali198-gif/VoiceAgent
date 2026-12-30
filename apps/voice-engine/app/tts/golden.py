"""Approved recordings ("golden takes") for an agent's most-used sentences.

The voice model reads the same sentence differently each time (measured 1 Dec: 7.9-12.7 s for one sentence, sometimes
with 'aa' pauses or breaths). For every sentence an agent says often (its greeting, the platform's fixed lines and the
customer's own `custom_settings.approved_phrases`), Callwise records several takes, scores them automatically (no long
pauses, no breaths, normal length) and keeps the smoothest. Whenever Maya says that exact sentence, the approved take is
played: same smooth delivery every time, and it starts instantly. Works the same for every customer."""
import asyncio
import hashlib
import json
import os
import re
import time
from typing import Dict, List, Optional

import numpy as np

from app.core.logging import get_logger

logger = get_logger("tts.golden")

GOLDEN_DIR = os.getenv("GOLDEN_AUDIO_DIR", "data/golden")
TAKES = int(os.getenv("GOLDEN_TAKES", "3"))
NAME_TAKES = int(os.getenv("GOLDEN_NAME_TAKES", "5"))   # sentences with brand/course names get more tries
_SENT_END = re.compile(r"(?<=[.!?।])\s+")


def _norm(text: str) -> str:
    t = (text or "").lower().strip()
    t = re.sub(r"[*_~`#>\"']", "", t)
    t = re.sub(r"\s+", " ", t)
    return re.sub(r"[.!?।,:;\s]+$", "", t)


def _squash(text: str) -> str:
    return re.sub(r"[\s.,!?।:;\"']+", "", (text or "").lower())


def split_sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENT_END.split((text or "").strip()) if s.strip()]


def score_take(pcm: bytes, sample_rate: int = 16000) -> Dict[str, float]:
    """Lower is better: long pauses inside the sentence, breath sounds, and (added later) distance from median length."""
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    fr = int(0.01 * sample_rate)
    n = len(x) // fr
    if n < 20:
        return {"pauses": 0, "breaths": 0, "secs": len(x) / sample_rate, "score": 0.0}
    f = x[: n * fr].reshape(n, fr)
    db = 20 * np.log10(np.sqrt(np.mean(f ** 2, axis=1)) + 1e-9)
    peak = np.percentile(db, 95)
    quiet = db < peak - 28
    voiced = np.where(~quiet)[0]
    pauses = 0
    if len(voiced):
        s = None
        for i in range(voiced[0], voiced[-1] + 1):
            if quiet[i] and s is None:
                s = i
            if not quiet[i] and s is not None:
                if i - s >= 25:          # 250 ms or more inside a sentence sounds like a hesitation
                    pauses += 1
                s = None
    spec = np.abs(np.fft.rfft(f * np.hanning(fr), axis=1)) + 1e-9
    flat = np.exp(np.mean(np.log(spec), axis=1)) / np.mean(spec, axis=1)
    br = ((db < peak - 15) & (db > peak - 35) & (flat > 0.35)).astype(int)
    breaths = int(np.sum((np.diff(np.r_[0, br]) == 1) & (np.convolve(br, np.ones(10), "same") >= 8)))
    return {"pauses": pauses, "breaths": breaths, "secs": len(x) / sample_rate,
            "score": float(300 * pauses + 300 * breaths)}


def _expected_names(sentence: str, overrides) -> list:
    """Names from the agent's pronunciation list that appear in this sentence: [(written, spoken)]."""
    out = []
    low = (sentence or "").lower()
    for o in overrides or []:
        w = str((o or {}).get("word") or "").strip()
        if w and w.lower() in low:
            spoken = o.get("te-IN") or o.get("default") or w
            if not any(w.lower() in x[0].lower() for x in out):
                out.append((w, spoken))
    return out


async def name_misses(pcm: bytes, names: list, api_key: str, language_code: str) -> int:
    """Listen back to a take (speech-to-text) and count names that did not come out right."""
    if not names or not api_key:
        return 0
    import io as _io, wave as _wave, httpx
    b = _io.BytesIO()
    w = _wave.open(b, "wb"); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(pcm); w.close()
    try:
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post("https://api.sarvam.ai/speech-to-text", headers={"api-subscription-key": api_key},
                             files={"file": ("t.wav", b.getvalue(), "audio/wav")},
                             data={"model": "saaras:v3", "mode": "transcribe", "language_code": language_code})
        heard = _squash(r.json().get("transcript", "")) if r.status_code == 200 else ""
    except Exception:
        return 0
    if not heard:
        return len(names)
    import difflib

    def heard_ok(target: str) -> bool:
        t = _squash(target)
        if not t:
            return True
        if t in heard:
            return True
        # same sound, different spelling ("sail"/"sale") is fine; a garbled or missing name is not
        best = max((difflib.SequenceMatcher(None, t, heard[i:i + len(t)]).ratio() for i in range(0, max(1, len(heard) - len(t) + 1))),
                   default=0.0)
        return best >= 0.75
    return sum(1 for written, spoken in names if not heard_ok(spoken) and not heard_ok(written))


class GoldenPhrases:
    _store: Dict[str, bytes] = {}          # key -> pcm
    _index: Dict[str, dict] = {}           # key -> info
    _squashed: Dict[str, set] = {}         # voice -> {squashed sentence}
    _loaded = False
    _locks: Dict[str, asyncio.Lock] = {}

    @staticmethod
    def voice_key(language_code: str, speaker: str) -> str:
        from app.tts.cache import TTSCacheManager
        return f"{language_code}|{speaker}|{TTSCacheManager.voice_profile(language_code)}"

    @classmethod
    def _key(cls, text: str, language_code: str, speaker: str) -> str:
        return hashlib.sha256(f"{cls.voice_key(language_code, speaker)}|{_norm(text)}".encode()).hexdigest()

    @classmethod
    def _load(cls) -> None:
        if cls._loaded:
            return
        cls._loaded = True
        idx = os.path.join(GOLDEN_DIR, "index.json")
        if not os.path.exists(idx):
            return
        try:
            for key, info in json.load(open(idx, encoding="utf-8")).items():
                p = os.path.join(GOLDEN_DIR, key + ".pcm")
                if os.path.exists(p):
                    cls._store[key] = open(p, "rb").read()
                    cls._index[key] = info
                    cls._squashed.setdefault(info["voice"], set()).add(_squash(info["text"]))
        except Exception as e:
            logger.warning(f"[GOLDEN] could not load approved recordings: {e}")

    @classmethod
    def _save(cls, key: str, pcm: bytes, info: dict) -> None:
        os.makedirs(GOLDEN_DIR, exist_ok=True)
        open(os.path.join(GOLDEN_DIR, key + ".pcm"), "wb").write(pcm)
        cls._store[key] = pcm
        cls._index[key] = info
        cls._squashed.setdefault(info["voice"], set()).add(_squash(info["text"]))
        tmp = os.path.join(GOLDEN_DIR, "index.json.tmp")
        json.dump(cls._index, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
        os.replace(tmp, os.path.join(GOLDEN_DIR, "index.json"))

    @staticmethod
    def spoken(text: str, language_code: str, overrides=None) -> str:
        from app.tts.text_normalizer import SpeechTextNormalizer
        return SpeechTextNormalizer.normalize_for_speech(text, language_code, overrides=overrides).strip()

    @classmethod
    def get(cls, text: str, language_code: str, speaker: str) -> Optional[bytes]:
        if os.getenv("GOLDEN_AUDIO", "true").lower() == "false":
            return None
        cls._load()
        return cls._store.get(cls._key(text, language_code, speaker))

    @classmethod
    def has_any(cls, language_code: str, speaker: str) -> bool:
        if os.getenv("GOLDEN_AUDIO", "true").lower() == "false":
            return False
        cls._load()
        return bool(cls._squashed.get(cls.voice_key(language_code, speaker)))

    @classmethod
    def match_state(cls, text_so_far: str, language_code: str, speaker: str) -> str:
        """'full'   : the first sentence is complete and has an approved take;
           'prefix' : still matches the start of an approved sentence (keep listening);
           'no'     : cannot be an approved sentence (speak live straight away)."""
        voice = cls._squashed.get(cls.voice_key(language_code, speaker)) or set()
        if not voice:
            return "no"
        sents = split_sentences(text_so_far)
        complete = bool(re.search(r"[.!?।]\s*$", text_so_far)) or len(sents) > 1
        first = sents[0] if sents else ""
        if complete:
            return "full" if _squash(first) in voice else "no"
        sq = _squash(text_so_far)
        return "prefix" if sq and any(v.startswith(sq) for v in voice) else "no"

    @classmethod
    async def ensure(cls, texts: List[str], language_code: str, tts, speaker: Optional[str] = None) -> int:
        """Record and approve takes for every sentence (and the whole text) that has none yet."""
        cls._load()
        speaker = speaker or tts.resolve_speaker(language_code)
        lock = cls._locks.setdefault(cls.voice_key(language_code, speaker), asyncio.Lock())
        made = 0
        async with lock:
            wanted = []
            for t in texts:
                t = (t or "").strip()
                if not t:
                    continue
                for s in ([t] if len(split_sentences(t)) == 1 else [t] + split_sentences(t)):
                    sp = cls.spoken(s, language_code, getattr(tts, "pronunciation_overrides", None))
                    if s not in wanted and cls._key(sp, language_code, speaker) not in cls._store:
                        wanted.append(s)
            overrides = getattr(tts, "pronunciation_overrides", None)
            api_key = getattr(tts, "api_key", None)
            for s in wanted:
                takes = []
                names = _expected_names(s, overrides)
                for _ in range(max(1, NAME_TAKES if names else TAKES)):
                    try:
                        pcm = await tts.synthesize_text(s, language_code=language_code, speaker=speaker, use_cache=False)
                    except Exception as e:
                        logger.warning(f"[GOLDEN] take failed for '{s[:40]}': {e}")
                        continue
                    if pcm and len(pcm) > 3200:
                        sc = score_take(pcm)
                        sc["name_misses"] = await name_misses(pcm, names, api_key, language_code) if names else 0
                        takes.append((pcm, sc))
                if not takes:
                    continue
                med = float(np.median([sc["secs"] for _, sc in takes]))
                # Fewest hesitations and breaths first (that is what callers hear as 'aa'); among equally clean
                # takes, the one closest to the usual length (not rushed, not stretched).
                best_pcm, best = min(takes, key=lambda t: (t[1]["name_misses"], t[1]["pauses"] + t[1]["breaths"],
                                                           abs(t[1]["secs"] - med)))
                sp = cls.spoken(s, language_code, getattr(tts, "pronunciation_overrides", None))
                cls._save(cls._key(sp, language_code, speaker), best_pcm,
                          {"text": s, "voice": cls.voice_key(language_code, speaker), "lang": language_code, "speaker": speaker,
                           "takes": len(takes), "pauses": best["pauses"], "breaths": best["breaths"],
                           "name_misses": best["name_misses"], "names": [n for n, _ in names],
                           "secs": round(best["secs"], 2), "created": time.time()})
                made += 1
                logger.info(f"[GOLDEN] approved take for '{s[:50]}' ({len(takes)} takes; names wrong={best['name_misses']} "
                            f"pauses={best['pauses']} breaths={best['breaths']} {best['secs']:.1f}s)")
        return made
