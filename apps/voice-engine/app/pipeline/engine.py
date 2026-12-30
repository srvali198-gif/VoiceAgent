"""Core Speech-to-Speech (S2S) Pipeline Engine coordinating VAD, STT, LLM, and TTS workers."""
import asyncio
import collections
import os
import re
import time
from typing import Optional, List
import numpy as np
from app.audio.frames import AudioFrame
from app.compliance import hooks
from app.core.config import get_settings
from app.audio.codec import AudioCodec
from app.audio.buffering import AudioChunker
from app.audio.ambience import AmbienceMixer, AmbienceController
from app.session.state import SessionState, TurnStateEnum, GreetingStateEnum, HandoffStateEnum
from app.session.events import SessionEvent, EventType
from app.conversation.handoff_detector import MultilingualHandoffDetector
from app.pipeline.queues import PipelineQueueBundle
from app.pipeline.turn_manager import TurnManager
from app.pipeline.cancellation import CancellationToken
from app.pipeline.structured_input import (
    StructuredInputMode,
    DigitNormalizer,
    StructuredInputDetector,
    NumericTurnAccumulator
)
from app.vad.base import VADProvider
from app.stt.base import STTProvider
from app.llm.base import LLMProvider
from app.tts.base import TTSProvider
from app.conversation.manager import ConversationManager
from app.conversation.language import LanguagePreferenceParser
from app.conversation.prompts import INAUDIBLE_CLARIFICATION_PHRASES, INAUDIBLE_ESCALATION_PHRASES
from app.conversation.router import FastQueryRouter, QueryComplexity
from app.whatsapp.models import WhatsAppTopic, ConsentState, WhatsAppIntentType
from app.whatsapp.detector import WhatsAppTopicDetector
from app.metrics.latency import TurnMetrics, LatencyTracker
from app.metrics.events import MetricsCollector
from app.core.logging import get_logger

logger = get_logger("pipeline.engine")

_BACKGROUND_TASKS: set = set()   # tasks that outlive a single call (e.g. recording approved takes)

# Module-level greeting audio cache for 0ms TTFB on subsequent calls
_GREETING_AUDIO_CACHE: dict[str, bytes] = {}
_GREETING_DISK_DIR = os.getenv("GREETING_AUDIO_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "greeting_cache")


def _greeting_disk_path(key: str, tts_provider) -> str:
    """File for one greeting: text + voice + language + the voice settings (speed, model, pace...)."""
    import hashlib
    settings_bits = "|".join(f"{n}={getattr(tts_provider, n, None)}" for n in
                             ("__class__", "model", "model_id", "voice_id", "pace", "speed", "speech_rate", "pitch", "loudness", "sample_rate"))
    overrides = getattr(tts_provider, "pronunciation_overrides", None)
    if overrides:
        import json
        settings_bits += json.dumps(overrides, sort_keys=True, ensure_ascii=False)
    settings_bits += str(getattr(tts_provider, "cache_tag", "") or "")
    digest = hashlib.sha256(f"{key}||{type(tts_provider).__name__}|{settings_bits}".encode("utf-8")).hexdigest()[:40]
    return os.path.join(_GREETING_DISK_DIR, f"{digest}.pcm")


def _greeting_disk_load(key: str, tts_provider) -> bytes | None:
    try:
        path = _greeting_disk_path(key, tts_provider)
        if os.path.isfile(path) and os.path.getsize(path) > 3200:
            with open(path, "rb") as fh:
                return fh.read()
    except Exception:  # noqa: BLE001  (disk problems never block a greeting)
        pass
    return None


def _greeting_disk_save(key: str, tts_provider, pcm: bytes) -> None:
    try:
        os.makedirs(_GREETING_DISK_DIR, exist_ok=True)
        path = _greeting_disk_path(key, tts_provider)
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(pcm)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        pass
_GREETING_SYNTHESIS_LOCKS: dict[str, asyncio.Lock] = {}

# Pure hesitation / filler tokens that should NEVER trigger LLM or TTS when uttered alone
PURE_FILLER_WORDS = {
    # English
    "um", "umm", "uh", "uhh", "hmm", "hm", "hmmm", "hmmmm", "mm", "mmm", "mhm", "m-hm",
    "ah", "ahh", "er", "uh-huh", "uh huh", "uhhuh",
    # Telugu romanized & script
    "ante", "antey", "aa", "aah", "oo",
    "ఉమ్", "ఉమ్మ్", "అంటే", "ఆ", "ఊ", "మ్మ్", "హ్మ్", "హ్మ", "మ్", "మ", "ఉ", "ఉఁ",
    # Hindi
    "हम्म", "हम",
}

# Confirmation / affirmative tokens that represent valid user answers ONLY if preceded by an assistant question
CONFIRMATION_WORDS = {
    # Telugu script & romanized
    "హా", "అవును", "అవునండి", "సరే", "సరేనండి", "చెప్పండి",
    "ha", "haa", "haan", "avunu", "avunandi", "sare", "sarenandi", "cheppandi",
    # English
    "yes", "yeah", "yep", "ok", "okay", "sure", "alright", "right", "correct",
    # Hindi
    "हाँ", "हां", "जी", "जी हाँ", "जी हां", "हा",
}


def detect_text_language(text: str, fallback: str = "en-IN") -> str:
    """Detect whether text is Telugu, Hindi, or English based on script and vocabulary."""
    if not text:
        return fallback
    clean = text.strip()
    if re.search(r'[\u0C00-\u0C7F]', clean):
        return "te-IN"
    if re.search(r'[\u0900-\u097F]', clean):
        return "hi-IN"
    clean_lower = clean.lower()
    is_tenglish = any(w in clean_lower.split() for w in [
        "entha", "yentha", "undha", "undi", "andi", "cheppandi", "gurinchi", "kavali", "kavalasina", "meerevaru", "matladali", "unnaya"
    ])
    if is_tenglish:
        return "te-IN"
    if bool(re.search(r'[a-zA-Z]', clean)):
        return "en-IN"
    return fallback


def _did_assistant_ask_confirmation_or_question(session: SessionState) -> bool:
    """
    Check if the immediate previous assistant message asked a confirmation or yes/no question.
    """
    if not session:
        return False

    last_text = ""
    if session.messages:
        for m in reversed(session.messages):
            if m.get("role") == "assistant" and m.get("content"):
                last_text = m.get("content", "").strip()
                break

    if not last_text and getattr(session, "last_response_text", None):
        last_text = session.last_response_text.strip()

    if getattr(session, "whatsapp_tracker", None) and session.whatsapp_tracker.active_awaiting_topic is not None:
        return True

    if "?" in last_text:
        return True

    # Telugu interrogative / confirmation markers
    telugu_question_markers = (
        "కావాలా", "సరేనా", "చెప్పమంటారా", "మాట్లాడించమంటారా", "మాట్లాడాలనుకుంటున్నారా",
        "తెలుసుకోవాలనుకుంటున్నారా", "వినిపిస్తోందా", "ఉన్నారా", "చేయమంటారా", "కదా",
        "సరిపోతుందా", "చెప్పగలరా", "అవునా", "కదూ", "పంపించమంటారా", "పంపమంటారా",
        "మాట్లాడొచ్చా", "చెప్పుకుందామా"
    )
    for marker in telugu_question_markers:
        if marker in last_text:
            return True

    # English / Hinglish question indicators
    lower = last_text.lower()
    english_markers = (
        "would you like", "do you want", "shall i", "should i", "can i", "could you",
        "is that correct", "right?", "okay?", "correct?", "are you looking", "prefer",
        "is now a good time", "shall we"
    )
    for marker in english_markers:
        if marker in lower:
            return True

    return False


_EMPTY_REPLY_FALLBACKS = {
    "te-IN": "క్షమించండి, సరిగ్గా వినిపించలేదు. ఇంకోసారి చెప్తారా?",
    "hi-IN": "माफ़ कीजिए, ठीक से सुनाई नहीं दिया। क्या आप दोबारा बताएंगे?",
    "en-IN": "Sorry, I didn't quite catch that. Could you say it again?",
}


_SENTENCE_END = re.compile(r"[.?!\u0964](?=\s|$)")


def apply_reply_length_guard(so_far: str, delta: str, max_sentences: int = 2, max_chars: int = 220,
                             min_sentence_chars: int = 15):
    """Return (delta_to_forward, stop). Stops a spoken reply after `max_sentences` real sentences (very short ones
    like 'Sure.' or 'సరే అండి.' do not count) or `max_chars`, cutting at a sentence end where possible."""
    combined = so_far + delta
    cut = None
    counted, prev = 0, 0
    for m in _SENTENCE_END.finditer(combined):
        end = m.end()
        if len(combined[prev:end].strip()) >= min_sentence_chars:
            counted += 1
            if counted >= max_sentences:
                cut = end
                break
        prev = end
    if cut is None and len(combined) > max_chars:
        ends = [m.end() for m in _SENTENCE_END.finditer(combined) if m.end() <= max_chars]
        if ends:
            cut = ends[-1]
        else:
            sp = combined.rfind(" ", 0, max_chars)
            cut = sp if sp > 0 else max_chars
    if cut is None:
        return delta, False
    keep = max(0, cut - len(so_far))
    return delta[:keep], True


def _turn_ts(turn_id: Optional[str]) -> int:
    """Creation time (ms) embedded in ids like turn_1794678537108_de5898d3; 0 if unknown."""
    try:
        return int(str(turn_id).split("_")[1])
    except (IndexError, ValueError):
        return 0


def empty_reply_fallback_text(language_code: Optional[str]) -> str:
    """Short clarification spoken when the LLM returns no text twice in a row."""
    if language_code and language_code.startswith("te"):
        return _EMPTY_REPLY_FALLBACKS["te-IN"]
    if language_code and language_code.startswith("hi"):
        return _EMPTY_REPLY_FALLBACKS["hi-IN"]
    return _EMPTY_REPLY_FALLBACKS["en-IN"]


# Phone-company messages such as "this call is now being recorded" (heard in English, Telugu or Hindi script)
_RECORDING_NOTICE_RE = re.compile(
    r"(?i)(being\s+recorded|may\s+be\s+recorded|call\s+is\s+(now\s+)?(being\s+)?record"
    r"|బీయింగ్\s*రికార్డ|కాల్\s*(ఇస్|ఈజ్)\s*(నౌ\s*)?(బీయింగ్\s*)?రికార్డ"
    r"|रिकॉर्ड\s*(की\s*जा|किया\s*जा)|बीइंग\s*रिकॉर्डेड)"
)


def _plain_words(text: str) -> list:
    t = re.sub(r"[^\w\u0900-\u097F\u0C00-\u0C7F]+", " ", (text or "").lower())
    return [w for w in t.split() if w]


_UNFINISHED_END = ("అంటే", "కానీ", "మరి", "ఇంకా", "అలాగే", "లేదా", "తర్వాత", "ఎందుకంటే", "and", "so", "but", "or",
                   "because", "then", "like", "और", "लेकिन", "तो", "या")


def ends_unfinished(text: str) -> bool:
    """The caller paused on a joining word ("అంటే", "కానీ", "and", "so"...): the sentence is not finished."""
    words = [w.strip(".,!?।") for w in (text or "").lower().split()]
    return bool(words) and words[-1] in _UNFINISHED_END and "?" not in text


def echo_similarity(inbound, outbound, min_lag: int = 640, max_lag: int = 19200) -> float:
    """How much the last 0.2 s of line audio looks like Maya's own audio from 40-1200 ms earlier (echo delay).
    A long window and realistic delays only, so normal speech does not match by chance (the old 20 ms check
    against a whole second matched real callers at 0.45-0.82)."""
    n = len(inbound)
    if outbound is None or n < 1600 or len(outbound) < n + min_lag:
        return 0.0
    seg = outbound[max(0, len(outbound) - n - max_lag): len(outbound) - min_lag].astype(np.float64)
    if len(seg) < n:
        return 0.0
    p = inbound.astype(np.float64) - float(np.mean(inbound))
    ps = float(np.sqrt(np.sum(p * p)))
    if ps < 1e-3:
        return 0.0
    nfft = 1 << (len(seg) + n - 1).bit_length()
    corr = np.fft.irfft(np.fft.rfft(seg, nfft) * np.conj(np.fft.rfft(p, nfft)), nfft)[: len(seg) - n + 1]
    c2 = np.cumsum(np.r_[0.0, seg * seg])
    c1 = np.cumsum(np.r_[0.0, seg])
    energy = c2[n:] - c2[:-n]
    mean = (c1[n:] - c1[:-n]) / n
    var = np.maximum(energy - n * mean * mean, 1e-9)
    return float(np.clip(np.max(np.abs(corr) / (ps * np.sqrt(var))), 0.0, 1.0))


def is_own_echo(heard: str, maya_text: str) -> bool:
    """Heard words that are mostly Maya's own words = her echo coming back down the line."""
    h, m = _plain_words(heard), set(_plain_words(maya_text))
    if not h or not m:
        return False
    return sum(1 for w in h if w in m) / len(h) >= 0.6


QUESTION_HINTS = ("?", "what", "how", "when", "where", "which", "who", "why", "fee", "ఏంటి", "ఎంత", "ఎలా", "ఎప్పుడు",
                  "ఎక్కడ", "ఎవరు", "ఎందుకు", "ఏ ", "ఏమి", "ఏం ", "క్యా", "क्या", "कितना", "कब", "कहाँ", "कैसे", "कौन")
_EN_QUESTION_START = ("is ", "are ", "do ", "does ", "can ", "could ", "will ", "would ", "should ", "what", "how",
                      "when", "where", "which", "who", "why")
# Telugu yes/no questions and requests end the verb with -ఆ (ఉందా, వస్తుందా, ఇస్తారా, చెప్తారా, అవుతుందా, ఉన్నాయా...)
_TE_QUESTION_END = ("ందా", "ుందా", "ారా", "ాయా", "ున్నాయా", "చ్చా", "వచ్చా", "ాలా", "కదా", "చెప్పండి", "చెప్తారా")
_HI_QUESTION_END = ("है क्या", "हैं क्या", "सकते हैं", "मिलेगा", "बताइए", "बताओ")


def caller_asked_something(text: str) -> bool:
    """A question or a request, also without '?' (speech-to-text often leaves it out)."""
    raw = (text or "").strip().lower()
    t = f" {raw} "
    if any(h in t for h in QUESTION_HINTS) or raw.startswith(_EN_QUESTION_START):
        return True
    words = [w.strip(".,!?।") for w in raw.split()]
    if any(w.endswith(_TE_QUESTION_END) for w in words if len(w) >= 2):
        return True
    return any(raw.rstrip(".?! ").endswith(h) for h in _HI_QUESTION_END)


CHARS_PER_SECOND = 13.0  # how fast Maya speaks (measured: 127 characters in 10 s at pace 1.25)


def played_part(text: str, played_ms: float, lag_ms: float = 150.0) -> str:
    """The part of Maya's sentence the caller had actually heard by now (the rest was never said)."""
    if not text:
        return ""
    n = int(max(0.0, played_ms - lag_ms) / 1000.0 * CHARS_PER_SECOND) + 12
    return text[: max(0, min(len(text), n))]


def echo_coverage(heard: str, maya_said: str) -> float:
    """Share of the heard letters that appear, in order, in what Maya said (tolerates small spelling slips)."""
    import difflib
    h = re.sub(r"[^\w\u0900-\u097F\u0C00-\u0C7F]+", "", (heard or "").lower())
    m = re.sub(r"[^\w\u0900-\u097F\u0C00-\u0C7F]+", "", (maya_said or "").lower())
    if not h or not m:
        return 0.0
    blocks = difflib.SequenceMatcher(None, h, m, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 3) / len(h)


def split_echo_prefix(heard: str, maya_said: str):
    """Speakerphone: the line can carry Maya's last words followed by the caller's own ("డెర్మటాలజీ ఆగండి
    ఆన్లైన్ ఉందా"). Returns (is_all_echo, caller_words)."""
    h, m = _plain_words(heard), set(_plain_words(maya_said))
    if not h:
        return True, ""
    if not m:
        return False, heard
    if echo_coverage(heard, maya_said) >= 0.8 and not caller_asked_something(heard):
        return True, ""
    k = 0
    while k < len(h) and h[k] in m:
        k += 1
    rest = h[k:]
    if not rest or (len(rest) < 2 and sum(1 for w in h if w in m) / len(h) >= 0.6):
        return True, ""
    if sum(1 for w in rest if w in m) / len(rest) >= 0.6:
        return True, ""
    return False, (" ".join(rest) if k else heard)


class ReplyMarkerFilter:
    """Removes [IGNORE] / [END_CALL] from the streamed reply (also when split across pieces) and remembers them."""
    MARKERS = ("[IGNORE]", "[END_CALL]")

    def __init__(self):
        self.pending = ""
        self.seen = set()

    def feed(self, delta: str) -> str:
        text = self.pending + (delta or "")
        self.pending = ""
        for m in self.MARKERS:
            if m in text:
                self.seen.add(m)
                text = text.replace(m, "")
        i = text.rfind("[")
        if i != -1 and "]" not in text[i:] and len(text) - i < 12 and any(m.startswith(text[i:]) for m in self.MARKERS):
            self.pending, text = text[i:], text[:i]
        return text

    def flush(self) -> str:
        t, self.pending = self.pending, ""
        return "" if any(m.startswith(t) for m in self.MARKERS) else t


def is_implausible_speech_rate(transcript_text: str, audio_duration_ms) -> bool:
    """More words than a person can say in that time (e.g. 10 words in 0.62 s): background voices or a garbled
    merge, not the caller. People speak about 2-4 words a second; above 7 with 5+ words is treated as noise."""
    if os.getenv("IMPLAUSIBLE_SPEECH_FILTER", "true").strip().lower() == "false":
        return False
    try:
        dur_s = float(audio_duration_ms or 0) / 1000.0
    except (TypeError, ValueError):
        return False
    words = len((transcript_text or "").split())
    return dur_s > 0 and words >= 5 and (words / dur_s) > 7.0


def is_filler_or_unprompted_backchannel(transcript_text: str, session: SessionState) -> tuple[bool, str]:
    """
    Evaluates whether a finalized transcript consists only of filler words or unprompted confirmations.
    Returns (should_ignore, reason).

    Rules:
    1. If transcript is empty or composed solely of PURE_FILLER_WORDS -> ignore (never trigger LLM/TTS).
    2. If transcript contains only CONFIRMATION_WORDS (or a mix of CONFIRMATION_WORDS and PURE_FILLER_WORDS):
       - If assistant just asked a question -> do NOT ignore (treat as valid user confirmation).
       - If assistant did NOT ask a question -> ignore as passive backchannel/hesitation.
    3. If transcript contains meaningful speech words -> do NOT ignore.
    """
    if not transcript_text:
        return False, "empty"

    if _RECORDING_NOTICE_RE.search(transcript_text):
        return True, "telephony_recording_notice"

    tokens = [w.lower().strip(".,?!-_\"':;") for w in transcript_text.split() if w.strip(".,?!-_\"':;")]
    if not tokens:
        return False, "no_valid_tokens"

    # Check if all tokens are pure fillers
    if all(t in PURE_FILLER_WORDS for t in tokens):
        return True, "pure_filler"

    all_filler_or_conf = PURE_FILLER_WORDS | CONFIRMATION_WORDS
    if all(t in all_filler_or_conf for t in tokens):
        # Utterance is made of confirmations (and optional fillers)
        if _did_assistant_ask_confirmation_or_question(session):
            return False, "valid_confirmation"
        else:
            return True, "unprompted_confirmation_or_backchannel"

    return False, "meaningful_speech"



class SpeechToSpeechEngine:
    """
    Asynchronous Speech-to-Speech Engine.
    Coordinates isolated worker loops for VAD, STT, Conversation/LLM, and TTS.
    """

    _cached_fast_audio: dict[str, bytes] = {}
    _cache_warmed: bool = False

    @classmethod
    async def warmup_fast_query_cache(cls, tts_provider):
        """Pre-cache standard FastQueryRouter Indic & English responses in-memory as raw PCM16 bytes for 0ms TTS latency."""
        from app.conversation.router import FastQueryRouter
        logger.info("[FAST_CACHE] Starting in-memory TTS pre-caching for FastQueryRouter responses...")
        count = 0
        for lang, text in FastQueryRouter.get_all_standard_responses():
            speaker_or_voice = (
                tts_provider.resolve_speaker(lang)
                if hasattr(tts_provider, "resolve_speaker")
                else (getattr(tts_provider, "voice_id", None) or getattr(tts_provider, "default_speaker", "ishita"))
            )
            cache_key = f"{lang}:{speaker_or_voice}:{text.strip()}"
            if cache_key in cls._cached_fast_audio:
                continue
            try:
                pcm = await tts_provider.synthesize_text(text, language_code=lang, speaker=speaker_or_voice)
                if pcm and len(pcm) > 0:
                    cls._cached_fast_audio[cache_key] = pcm
                    count += 1
            except Exception as e:
                logger.warning(f"[FAST_CACHE] Failed to pre-cache ({lang}) '{text[:30]}...': {e}")
        logger.info(f"[FAST_CACHE] Pre-cached {count} FastQueryRouter audio responses in memory (total cached: {len(cls._cached_fast_audio)})")

    def __init__(
        self,
        session: SessionState,
        vad_provider: VADProvider,
        stt_provider: STTProvider,
        llm_provider: LLMProvider,
        tts_provider: TTSProvider,
        conversation_manager: ConversationManager,
        queues: Optional[PipelineQueueBundle] = None,
        latency_tracker: Optional[LatencyTracker] = None,
        min_silence_duration_ms: int = 350,
        structured_input_silence_ms: int = 1200,
        min_speech_duration_ms: int = 40,
        min_barge_in_duration_ms: int = 180,
        barge_in_min_confidence: float = 0.70,
        barge_in_min_rms: float = 0.025,
        vocal_energy_ratio_threshold: float = 0.50,
        ambience_mixer: Optional[AmbienceMixer] = None,
    ):
        self.session = session
        self.vad_provider = vad_provider
        self.stt_provider = stt_provider
        self.llm_provider = llm_provider
        self.tts_provider = tts_provider
        self.conversation_manager = conversation_manager
        self.queues = queues or PipelineQueueBundle()
        self.latency_tracker = latency_tracker or MetricsCollector.get_tracker()

        if ambience_mixer is not None:
            self.ambience_mixer = ambience_mixer
        else:
            try:
                from app.core.config import get_settings
                _cfg = get_settings()
                sess_amb_enabled = getattr(session, "ambient_enabled", None)
                eff_amb_enabled = _cfg.voice_ambience_enabled if sess_amb_enabled is None else bool(sess_amb_enabled)
                eff_amb_type = getattr(session, "ambient_profile", None) or _cfg.voice_ambience_type
                eff_amb_level = _cfg.voice_ambience_level_db
                # The agent's own background (custom_settings.ambience) plays all through the call: under its
                # speech, while the caller talks and in the pauses.
                eff_amb_enabled, eff_amb_type, eff_amb_level = self._agent_ambience(
                    session, eff_amb_enabled, eff_amb_type, eff_amb_level)
                self.ambience_mixer = AmbienceMixer(
                    enabled=eff_amb_enabled,
                    ambience_type=eff_amb_type,
                    level_db=eff_amb_level,
                    ambience_dir=_cfg.voice_ambience_dir,
                    sample_rate=getattr(session, "client_sample_rate", 16000) or 16000
                )
            except Exception as e:
                logger.warning(f"[AMBIENCE] Failed to initialize AmbienceMixer: {e}. Ambience disabled.")
                self.ambience_mixer = None

        self.ambience_controller = AmbienceController(self.ambience_mixer) if self.ambience_mixer else None
        self._outbound_seq = 0
        # Mid-call silent-turn fixes: remember which caller turns produced a valid transcript and which
        # were discarded as filler/noise, so an answer is never judged against a newer, unrelated turn.
        self._valid_user_turn_ids: set = set()
        self._turn_k_by_id: dict = {}
        self._agent_lines_per_turn: dict = {}
        self._pending_agent_lines: dict = {}
        self._gens_playing: set = set()
        self._discarded_turn_ids: set = set()
        self._tts_gate_decisions: dict = {}
        try:
            from app.core.config import get_settings as _gs
            self._max_reply_sentences = max(1, int(getattr(_gs(), "max_sentences", 2) or 2))
        except Exception:
            self._max_reply_sentences = 2
        self._turn_answer_text: dict = {}      # turn_id -> complete answer text
        self._turn_first_audio_ms: dict = {}   # turn_id -> wall ms when its first audio was produced
        self._last_interrupt: Optional[dict] = None  # {'turn': id, 'at': ms} of the last caller barge-in
        self._played_ms_by_gen: dict = {}
        self._resumed_turns: set = set()

        calc_normal_silence = max(600, int(min_silence_duration_ms)) if min_silence_duration_ms in (300, 350) else int(min_silence_duration_ms)
        self.turn_manager = TurnManager(
            session=self.session,
            queues=self.queues,
            min_silence_duration_ms=min_silence_duration_ms,
            normal_silence_ms=calc_normal_silence,
            short_utterance_silence_ms=int(min_silence_duration_ms),
            language_selection_silence_ms=int(min_silence_duration_ms),
            structured_input_silence_ms=structured_input_silence_ms,
            min_speech_duration_ms=min_speech_duration_ms,
            min_barge_in_duration_ms=min_barge_in_duration_ms,
            barge_in_min_confidence=barge_in_min_confidence,
            barge_in_min_rms=barge_in_min_rms,
            vocal_energy_ratio_threshold=vocal_energy_ratio_threshold,
            on_barge_in_callback=self._handle_barge_in_event
        )

        self._running = False
        self._tasks: List[asyncio.Task] = []
        self._current_metrics: Optional[TurnMetrics] = None
        self._outbound_ref_buffer: collections.deque = collections.deque(maxlen=100)
        _locked_lang = None
        if getattr(session, "response_language_policy", None) in ("locked_with_explicit_switch", "strict_locked"):
            _pl = getattr(session, "primary_language", None)
            if _pl in ("en-IN", "hi-IN", "te-IN"):
                _locked_lang = _pl
        # Locked calls transcribe in their own language from the first word: auto-detect returned English
        # translations of Telugu speech and flipped the whole call to English.
        if hasattr(self.stt_provider, "create_streaming_session"):
            try:
                self._stt_session = self._open_stt_session(language_code=_locked_lang)
            except TypeError:
                self._stt_session = self._open_stt_session()
        else:
            self._stt_session = None
        self._active_llm_task: Optional[asyncio.Task] = None
        self._outbound_scheduler_task: Optional[asyncio.Task] = None

    def _mix_outbound_frame(
        self,
        frame: AudioFrame,
        is_final: bool = False,
        is_turn_start: bool = False,
        is_turn_end: Optional[bool] = None
    ) -> AudioFrame:
        """Mix ambient room tone into outgoing assistant speech frame if ambience is enabled."""
        try:
            if self.ambience_controller and self.ambience_controller.is_enabled:
                return self.ambience_controller.process_speech_frame(
                    frame,
                    is_final=is_final,
                    is_turn_start=is_turn_start,
                    is_turn_end=is_turn_end
                )
            elif self.ambience_mixer and self.ambience_mixer.is_enabled:
                return self.ambience_mixer.mix(
                    frame,
                    is_final=is_final,
                    is_turn_start=is_turn_start,
                    is_turn_end=is_turn_end
                )
        except Exception as e:
            logger.warning(f"[AMBIENCE] Mixing failed ({e}); falling back to clean speech.")
            return frame
        return frame

    def _cancel_active_llm_task(self, reason: str = "Preempted"):
        """Immediately cancel any running background LLM task to eliminate head-of-line blocking."""
        if hasattr(self, "_active_llm_task") and self._active_llm_task and not self._active_llm_task.done():
            logger.info(f"[LLM_CANCEL] Preempting active LLM generation task: {reason}")
            self._active_llm_task.cancel()
            self._active_llm_task = None

    def _handle_barge_in_event(self, old_turn_id: str, old_gen_id: str):
        """Emit cancellation event when barge-in occurs."""
        self._last_interrupt = {"turn": old_turn_id, "gen": old_gen_id, "at": time.time() * 1000,
                                "played_ms": self._played_ms_by_gen.get(old_gen_id, 0.0)}
        # Immediately kill running background LLM generation
        self._cancel_active_llm_task("Barge-in interruption")
        if self.session:
            if hasattr(self.session, "cancel_generation"):
                self.session.cancel_generation(old_gen_id)
            elif hasattr(self.session, "cancelled_generation_ids"):
                self.session.cancelled_generation_ids.add(old_gen_id)
            self.session.is_bot_speaking = False
            self.session.is_greeting_playing = False
            self.session.playback_estimated_end_time_ms = 0.0
        # Drain obsolete speech from output queues
        self.queues.flush_output_queues()
        # Note: Persistent ambience controller remains active to keep natural room background

        barge_in_event = SessionEvent(
            event=EventType.RESPONSE_CANCELLED,
            session_id=self.session.session_id,
            turn_id=old_turn_id,
            generation_id=old_gen_id,
            data={"reason": "User interrupted AI response", "interrupted_at_ms": time.time() * 1000}
        )
        self._emit_event(barge_in_event)
        
        # Emit immediate audio flush command
        flush_event = SessionEvent(
            event=EventType.AUDIO_FLUSH,
            session_id=self.session.session_id,
            turn_id=old_turn_id,
            generation_id=old_gen_id
        )
        self._emit_event(flush_event)

        # Emit explicit audio playback stop command for client-side physical speaker
        stop_event = SessionEvent(
            event=EventType.AUDIO_PLAYBACK_STOP,
            session_id=self.session.session_id,
            turn_id=old_turn_id,
            generation_id=old_gen_id,
            data={"reason": "Hard barge-in stop requested", "interrupted_at_ms": time.time() * 1000}
        )
        self._emit_event(stop_event)

        if self._current_metrics and self._current_metrics.turn_id == old_turn_id:
            self._current_metrics.barge_in_trigger_time_ms = time.time() * 1000
            self._current_metrics.barge_in_flushed_time_ms = time.time() * 1000

    def _emit_event(self, event: SessionEvent):
        """Push event to output queue non-blockingly."""
        try:
            self.queues.event_out_queue.put_nowait(event)
        except asyncio.QueueFull:
            logger.warning("Event output queue is full, dropping event")

    @staticmethod
    def _agent_ambience(session, enabled, profile, level_db):
        """custom_settings.ambience = {"enabled": true, "profile": "cafe", "level_db": -16} -> (enabled, profile, level)."""
        try:
            cs = (getattr(session, "speech_config", None) or {}).get("custom_settings") or {}
            amb = cs.get("ambience")
            if not isinstance(amb, dict) or not amb:
                return enabled, profile, level_db
            if "enabled" in amb:
                enabled = bool(amb["enabled"])
            prof = str(amb.get("profile") or "").strip().lower()
            if prof and all(ch.isalnum() or ch in "_-" for ch in prof):
                profile = prof
            if amb.get("level_db") is not None:
                level_db = max(-60.0, min(-6.0, float(amb["level_db"])))
        except Exception as e:
            logger.warning(f"[AMBIENCE] agent background setting ignored: {e}")
        return enabled, profile, level_db

    def _open_stt_session(self, **kwargs):
        """Open live listening; give it the agent's key terms when the provider supports them."""
        import inspect as _inspect
        create = self.stt_provider.create_streaming_session
        try:
            accepts = "keyterms" in _inspect.signature(create).parameters
        except (TypeError, ValueError):
            accepts = False
        if accepts:
            kwargs["keyterms"] = self._agent_keyterms()
        return create(**kwargs)

    def _agent_keyterms(self) -> list:
        """Names this agent's callers will say. Its own key-term list is used exactly as given (tested: a few rare names
        help; common words like "offer letter" pull other speech toward them). Without a list, the pronunciation names."""
        try:
            cs = (getattr(self.session, "speech_config", None) or {}).get("custom_settings") or {}
            if cs.get("keyterms"):
                return list(cs["keyterms"])
            return [o.get("word") for o in (cs.get("pronunciations") or []) if isinstance(o, dict) and o.get("word")]
        except Exception:
            return []

    def _recent_spoken(self) -> str:
        """Maya's last few spoken lines (greeting, answers, system lines): her echo can only repeat these."""
        return " ".join(list(getattr(self, "_spoken_texts", []))[-3:])

    def _emit_assistant_transcript(
        self,
        text: str,
        turn_id: Optional[str] = None,
        generation_id: Optional[str] = None,
        language: Optional[str] = None,
        turn_index: Optional[int] = None,
        defer: bool = False,
    ):
        """Emit canonical transcript.final event for AI Assistant / Maya response."""
        try:
            if not hasattr(self, "_spoken_texts"):
                self._spoken_texts = collections.deque(maxlen=6)
            self._spoken_texts.append(str(text or ""))
        except Exception:
            pass
        clean_text = str(text or "").strip()
        if not clean_text:
            return
        tid = turn_id or (self.session.current_turn.turn_id if self.session.current_turn else "turn_0")
        gid = generation_id or (self.session.current_turn.generation_id if self.session.current_turn else "gen_0")
        lang = language or self.session.preferred_language or self.session.language or "en-IN"
        if turn_index is None:
            k = self._turn_k_by_id.get(tid)
            if k is None:
                k = getattr(self.session.current_turn, "turn_index", None) or self.session.turn_count or 0
            n = self._agent_lines_per_turn.get(k, 0) + 1
            self._agent_lines_per_turn[k] = n
            turn_index = k * 10 + min(n, 9)

        if defer and gid not in self._gens_playing:
            # Record only once this reply's audio actually starts (dropped replies are never saved).
            self._pending_agent_lines[gid] = (clean_text, tid, gid, lang, int(turn_index))
            return
        self._send_agent_line(clean_text, tid, gid, lang, int(turn_index))

    def _send_agent_line(self, clean_text, tid, gid, lang, turn_index):
        self._emit_event(SessionEvent(
            event=EventType.TRANSCRIPT_FINAL,
            session_id=self.session.session_id,
            turn_id=tid,
            generation_id=gid,
            data={
                "text": clean_text,
                "transcript": clean_text,
                "speaker": "agent",
                "role": "assistant",
                "turn_index": int(turn_index),
                "language": lang,
                "confidence": 1.0,
                "call_id": self.session.call_id,
                "session_id": self.session.session_id,
            }
        ))

    async def _outbound_audio_scheduler_loop(self):
        """
        Persistent Session-Level Serialized Outbound Audio Scheduler.
        Runs at exact 20ms cadence (50 frames per second) throughout the entire active call session.
        - When speech frames are present in audio_out_queue: mixes continuous room ambience underneath speech.
        - When no speech frames are present: generates continuous comfort room ambience (quiet fan sound).
        - Maintains continuous sample cursor and sequence ordering across multiple conversational turns.
        """
        frame_duration_sec = 0.020
        next_frame_time = time.monotonic()
        last_turn_id = "initial"
        last_gen_id = "initial"

        logger.info(f"[OUTBOUND_SCHEDULER_STARTED] session_id={self.session.session_id}")

        while self._running and getattr(self.session, "is_active", True):
            now = time.monotonic()
            delay = next_frame_time - now
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -0.040:
                # Reset clock if lag exceeds 2 frames to avoid burst catch-up
                next_frame_time = now

            next_frame_time += frame_duration_sec

            # 1. Fetch next valid speech frame (discarding any cancelled generations)
            speech_frame: Optional[AudioFrame] = None
            while not self.queues.audio_out_queue.empty():
                try:
                    cand = self.queues.audio_out_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                cand_gen = getattr(cand, "generation_id", None) or (cand.metadata.get("generation_id") if hasattr(cand, "metadata") else None)
                if cand_gen and self.session.is_generation_cancelled(cand_gen):
                    continue
                speech_frame = cand
                break

            if speech_frame is not None:
                # Active speech frame!
                turn_id = getattr(speech_frame, "turn_id", None) or (speech_frame.metadata.get("turn_id") if hasattr(speech_frame, "metadata") else None) or last_turn_id
                gen_id = getattr(speech_frame, "generation_id", None) or (speech_frame.metadata.get("generation_id") if hasattr(speech_frame, "metadata") else None) or last_gen_id
                lang = getattr(speech_frame, "language", None) or (speech_frame.metadata.get("language") if hasattr(speech_frame, "metadata") else None) or getattr(self.session, "language", "en-IN")
                last_turn_id = turn_id
                last_gen_id = gen_id

                self.session.is_bot_speaking = True
                self._last_activity_mono = time.monotonic()
                self.session.active_playback_generation_id = gen_id
                self.session.active_playback_turn_id = turn_id
                self.session.extend_playback_deadline(20.0)

                if self.ambience_controller and self.ambience_controller.is_enabled:
                    out_frame = self.ambience_controller.process_speech_frame(speech_frame, is_final=speech_frame.is_final)
                elif self.ambience_mixer and self.ambience_mixer.is_enabled:
                    out_frame = self.ambience_mixer.mix(speech_frame, is_final=speech_frame.is_final, is_speech=True)
                else:
                    out_frame = speech_frame

                # How much of each reply has really gone out (for "what did the caller hear" checks).
                self._played_ms_by_gen[gen_id] = self._played_ms_by_gen.get(gen_id, 0.0) + 20.0
                self._last_speech_out_mono = time.monotonic()
                # Quiet sound near the phone: lower Maya's volume (~8 dB) instead of cutting her off.
                if getattr(self.session, "duck_until_ms", 0.0) > time.time() * 1000:
                    try:
                        import numpy as _np
                        _x = _np.frombuffer(out_frame.data, dtype=_np.int16).astype(_np.float32) * 0.4
                        out_frame.data = _np.clip(_x, -32767, 32767).astype(_np.int16).tobytes()
                    except Exception:
                        pass

                self._outbound_seq += 1
                out_frame.seq = self._outbound_seq
                self._outbound_ref_buffer.append(out_frame.to_numpy_float32())
                if self._current_metrics and self._current_metrics.turn_id == turn_id and self._current_metrics.first_audio_frame_sent_time_ms == 0.0:
                    self._current_metrics.first_audio_frame_sent_time_ms = time.time() * 1000

                b64_audio = AudioCodec.frame_to_base64(out_frame)
                self._emit_event(SessionEvent(
                    event=EventType.AUDIO_OUTPUT,
                    session_id=self.session.session_id,
                    turn_id=turn_id,
                    generation_id=gen_id,
                    data={
                        "data": b64_audio,
                        "seq": self._outbound_seq,
                        "sample_rate": out_frame.sample_rate,
                        "duration_ms": out_frame.duration_ms,
                        "language": lang,
                        "cancellation_cycle": getattr(self.session, "cancellation_cycle_id", 0),
                        "is_final": out_frame.is_final,
                        "frame_type": "speech",
                    }
                ))
            else:
                # No speech frame available: caller speaking, listening, thinking, or turn pause!
                self.session.is_bot_speaking = False
                if self.session.active_playback_generation_id == last_gen_id:
                    self.session.active_playback_generation_id = None

                if (self.ambience_controller and self.ambience_controller.is_enabled) or (self.ambience_mixer and self.ambience_mixer.is_enabled):
                    if self.ambience_controller:
                        comfort_frame = self.ambience_controller.generate_comfort_frame(duration_ms=20, sample_rate=16000, seq=self._outbound_seq + 1)
                    else:
                        comfort_frame = self.ambience_mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, seq=self._outbound_seq + 1)

                    self._outbound_seq += 1
                    comfort_frame.seq = self._outbound_seq
                    self._outbound_ref_buffer.append(comfort_frame.to_numpy_float32())

                    b64_audio = AudioCodec.frame_to_base64(comfort_frame)
                    self._emit_event(SessionEvent(
                        event=EventType.AUDIO_OUTPUT,
                        session_id=self.session.session_id,
                        turn_id=last_turn_id,
                        generation_id=f"ambience_{self.session.session_id}",
                        data={
                            "data": b64_audio,
                            "seq": self._outbound_seq,
                            "sample_rate": comfort_frame.sample_rate,
                            "duration_ms": comfort_frame.duration_ms,
                            "language": getattr(self.session, "language", "en-IN"),
                            "cancellation_cycle": getattr(self.session, "cancellation_cycle_id", 0),
                            "is_final": False,
                            "frame_type": "comfort_ambience",
                        }
                    ))

        logger.info(f"[OUTBOUND_SCHEDULER_STOPPED] session_id={self.session.session_id} total_frames={self._outbound_seq}")

    async def start(self):
        """Start asynchronous worker loops."""
        if self._running:
            return
        self._running = True
        if hasattr(self.vad_provider, "reset"):
            self.vad_provider.reset()
        logger.info(f"[INBOUND_SESSION_STARTED] engine_started session_id={self.session.session_id}", extra={"session_id": self.session.session_id})

        if self.ambience_controller:
            self.ambience_controller.start()

        # Warm up FastRouter in-memory TTS cache in the background only if explicitly enabled
        from app.core.config import get_settings
        _cfg = get_settings()
        if _cfg.enable_startup_tts_precache and not SpeechToSpeechEngine._cache_warmed:
            SpeechToSpeechEngine._cache_warmed = True
            asyncio.create_task(SpeechToSpeechEngine.warmup_fast_query_cache(self.tts_provider))

        # Approved takes are recorded in the background and must finish even if this call ends first.
        _t = asyncio.create_task(self._ensure_approved_takes(), name="approved_takes")
        _BACKGROUND_TASKS.add(_t)
        _t.add_done_callback(_BACKGROUND_TASKS.discard)
        self._outbound_scheduler_task = asyncio.create_task(self._outbound_audio_scheduler_loop(), name="outbound_scheduler")
        self._tasks = [
            self._outbound_scheduler_task,
            asyncio.create_task(self._vad_worker(), name="vad_worker"),
            asyncio.create_task(self._llm_worker(), name="llm_worker"),
            asyncio.create_task(self._tts_worker(), name="tts_worker"),
            asyncio.create_task(self._greeting_or_fallback(), name="greeting_worker"),
            asyncio.create_task(self._prewarm_providers(), name="prewarm_worker"),
            asyncio.create_task(self._silence_watchdog(), name="silence_watchdog"),
        ]

    def _track_overlap_speech(self, is_speech: bool, data: bytes, transition, echo_corr: float = 0.0) -> None:
        """Collect caller speech that happens while Maya is talking but was not accepted as an interruption
        (e.g. the echo guard mistook it for Maya's own voice). It is checked once the speech pauses."""
        if transition in ("BARGE_IN", "SPEECH_STARTED"):
            self._last_speech_start_ms = time.time() * 1000
        if os.getenv("OVERLAP_SAFETY_NET", "true").lower() == "false":
            return
        s = self.session
        if not hasattr(self, "_ov_buf"):
            self._ov_buf, self._ov_speech_ms, self._ov_quiet_ms, self._ov_turn = bytearray(), 0.0, 0.0, None
        if transition in ("BARGE_IN", "SPEECH_STARTED"):
            self._ov_buf.clear(); self._ov_speech_ms = self._ov_quiet_ms = 0.0; self._ov_turn = None; self._ov_echo_ms = 0.0
            return
        playing = bool(getattr(s, "is_bot_speaking", False) or getattr(s, "active_playback_generation_id", None)
                       or getattr(s, "is_greeting_playing", False))
        if playing and is_speech:
            if not self._ov_buf:
                self._ov_turn = getattr(s, "active_playback_turn_id", None) or (s.current_turn.turn_id if s.current_turn else None)
                self._ov_gen = getattr(s, "active_playback_generation_id", None)
                self._ov_playing_text = self._turn_answer_text.get(self._ov_turn) or getattr(s, "last_response_text", "") or ""
            self._ov_buf.extend(data); self._ov_speech_ms += 20.0; self._ov_quiet_ms = 0.0
            self._ov_echo_ms = getattr(self, "_ov_echo_ms", 0.0) + (20.0 if echo_corr >= 0.8 else 0.0)
        elif self._ov_buf:
            self._ov_buf.extend(data); self._ov_quiet_ms += 20.0
        if len(self._ov_buf) > 16000 * 2 * 15:
            del self._ov_buf[: len(self._ov_buf) - 16000 * 2 * 15]
        if self._ov_buf and self._ov_speech_ms >= 600.0 and (self._ov_quiet_ms >= 400.0 or not playing):
            echo_share = getattr(self, "_ov_echo_ms", 0.0) / max(self._ov_speech_ms, 1.0)
            audio = bytes(self._ov_buf)
            maya_text = self._maya_heard_text(getattr(self, "_ov_playing_text", ""), getattr(self, "_ov_gen", None)) \
                + " " + self._maya_heard_text(self._recent_spoken(), None)
            self._ov_buf.clear(); self._ov_speech_ms = self._ov_quiet_ms = 0.0; self._ov_echo_ms = 0.0
            if echo_share >= 0.7:
                logger.info(f"[OVERLAP_ECHO_CONFIRMED] {echo_share:.0%} of the sound matched Maya's own audio; not transcribed")
                return
            asyncio.create_task(self._check_overlap_speech(audio, maya_text))
        elif self._ov_buf and self._ov_speech_ms < 600.0 and self._ov_quiet_ms >= 1500.0:
            self._ov_buf.clear(); self._ov_speech_ms = self._ov_quiet_ms = 0.0

    def _maya_heard_text(self, text: str, gen_id) -> str:
        """What the caller could have heard from Maya: the played part, in both written and spoken form
        (e.g. 'Dermatology' and 'డెర్మటాలజీ'), so a script difference never looks like new words."""
        played = played_part(text, getattr(self, "_played_ms_by_gen", {}).get(gen_id, 1e9) if gen_id else 1e9)
        try:
            from app.tts.text_normalizer import SpeechTextNormalizer
            lang = self.session.preferred_language or self.session.language or "en-IN"
            spoken = SpeechTextNormalizer.normalize_for_speech(
                played, lang, overrides=getattr(self.tts_provider, "pronunciation_overrides", None))
        except Exception:
            spoken = ""
        return f"{played} {spoken}"

    async def _check_overlap_speech(self, audio: bytes, maya_text: str) -> None:
        """Write down the kept speech. Same words as Maya's own sentence -> it was echo. Different words -> the
        caller really spoke: stop Maya if she is still talking and answer the caller."""
        s = self.session
        try:
            lang = s.preferred_language or getattr(s, "primary_language", None) or s.language or "en-IN"
            res = await asyncio.wait_for(self.stt_provider.transcribe_audio(audio, sample_rate=16000, language_code=lang), 5.0)
        except Exception as e:
            logger.info(f"[OVERLAP_CHECK] transcription skipped: {e}")
            return
        text = (getattr(res, "text", "") or "").strip()
        all_echo, caller_words = split_echo_prefix(text, maya_text)
        if not text or all_echo:
            logger.info(f"[OVERLAP_ECHO_CONFIRMED] '{text[:60]}' matches Maya's own words; ignored")
            return
        if caller_words != text:
            logger.info(f"[OVERLAP_ECHO_STRIPPED] '{text[:60]}' -> caller said '{caller_words[:60]}'")
            text = caller_words
            try:
                res.text = caller_words
            except Exception:
                res = type("STTRes", (), {"text": caller_words, "language_code": getattr(res, "language_code", None),
                                          "confidence": getattr(res, "confidence", 0.8)})()
        ignore, why = is_filler_or_unprompted_backchannel(text, s)
        if ignore or (not caller_asked_something(text) and self._is_background_level(audio, learn=False)):
            logger.info(f"[OVERLAP_IGNORED] '{text[:60]}' ({why if ignore else 'background level'})")
            return
        logger.info(f"[OVERLAP_CALLER_RECOVERED] caller spoke over Maya; answering: '{text[:80]}'")
        playing = bool(getattr(s, "is_bot_speaking", False) or getattr(s, "active_playback_generation_id", None))
        if playing:
            self.turn_manager.trigger_barge_in(reason="Caller speech recovered by overlap check")
        turn = s.current_turn
        await self._process_stt_turn(audio, turn.turn_id, turn.generation_id, turn.cancellation_token, precomputed_stt=res)

    def _is_background_level(self, audio: bytes, learn: bool = True) -> bool:
        """Compare this turn's speech loudness with the caller's own usual level (median of earlier turns).
        More than BACKGROUND_LEVEL_DB (12 dB) quieter = someone else near the phone. Soft callers are measured
        against themselves, so they are never cut off."""
        margin = float(os.getenv("BACKGROUND_LEVEL_DB", "12"))
        if margin <= 0 or not audio:
            return False
        import numpy as _np
        x = _np.frombuffer(audio[: len(audio) // 2 * 2], dtype=_np.int16).astype(_np.float32) / 32768.0
        n = len(x) // 320
        if n < 5:
            return False
        rms = _np.sqrt(_np.mean(x[: n * 320].reshape(n, 320) ** 2, axis=1)) + 1e-9
        voiced = rms[rms > max(0.003, float(_np.percentile(rms, 90)) * 0.25)]
        if len(voiced) < 5:
            return False
        level = float(20 * _np.log10(_np.median(voiced)))
        levels = getattr(self, "_caller_levels_db", None)
        if levels is None:
            levels = self._caller_levels_db = []
        quiet = len(levels) >= 2 and level < float(_np.median(levels)) - margin
        if learn and not quiet:
            levels.append(level)
            del levels[:-8]
            try:
                self.session.caller_level_db = float(_np.median(levels))
            except Exception:
                pass
        if quiet:
            logger.info(f"[BACKGROUND_LEVEL] turn level {level:.1f} dB vs caller usual {float(_np.median(levels)):.1f} dB")
        return quiet

    async def _ensure_approved_takes(self):
        """Record and approve the smoothest take of this agent's most-used sentences (once per voice setting)."""
        if getattr(self.tts_provider, "soft_delivery", False) or os.getenv("GOLDEN_AUDIO", "true").lower() == "false" or not hasattr(self.tts_provider, "resolve_speaker"):
            return
        try:
            from app.tts.golden import GoldenPhrases
            s = self.session
            lang = getattr(s, "primary_language", None) or s.preferred_language or s.language or "en-IN"
            sc = getattr(s, "speech_config", None) or {}
            cs = sc.get("custom_settings") if isinstance(sc, dict) else {}
            texts = [sc.get("welcome_message") if isinstance(sc, dict) else None,
                     self.SILENCE_CHECK_TEXT.get(lang), self._silence_goodbye(lang)]
            ap = (cs or {}).get("approved_phrases") or []
            texts += list(ap.get(lang) or []) if isinstance(ap, dict) else list(ap)
            await asyncio.sleep(3.0)    # let the greeting go first
            n = await GoldenPhrases.ensure([t for t in texts if t], lang, self.tts_provider)
            if n:
                logger.info(f"[GOLDEN] {n} approved takes recorded for agent {s.agent_id}")
        except Exception as e:
            logger.warning(f"[GOLDEN] approved takes skipped: {e}")

    async def _greeting_or_fallback(self):
        """Start-of-call check: when the speech/AI provider is down, the caller hears a recorded message and is
        transferred to a person (or asked to call back) instead of silence."""
        from app.core import service_health as sh
        if sh.is_down():
            await self._play_fallback_and_transfer("provider_down_at_call_start")
            return
        await self._send_initial_language_prompt()

    def _handoff_number(self):
        cfg = getattr(self.session, "handoff_config", None) or {}
        sc = getattr(self.session, "speech_config", None) or {}
        cfg = cfg or (sc.get("handoff_config") if isinstance(sc, dict) else {}) or {}
        if isinstance(cfg, dict) and cfg.get("human_handoff_enabled") and cfg.get("human_handoff_number"):
            return cfg.get("human_handoff_number")
        return None

    async def _play_fallback_and_transfer(self, reason: str):
        """Recorded apology (no API call) + existing human transfer; if no transfer number, ask to call later and end."""
        from app.core import service_health as sh
        if getattr(self, "_fallback_done", False):
            return
        self._fallback_done = True
        s = self.session
        lang = s.current_response_language or s.preferred_language or getattr(s, "primary_language", None) or s.language or "en-IN"
        can_transfer = bool(self._handoff_number())
        kind = "transfer" if can_transfer else "call_later"
        pcm, text = sh.load_fallback_pcm(kind, lang)
        turn = s.current_turn
        turn_id = turn.turn_id if turn else "fallback"
        gen_id = f"fallback_{int(time.time())}"
        cs = (getattr(s, "speech_config", None) or {}).get("custom_settings") or {}
        await sh.send_alert(f"call_fallback_{s.organization_id}",
                            f"A caller got the technical-problem message ({reason}) for org {s.organization_id}.",
                            cs.get("alert_webhook") if isinstance(cs, dict) else None)
        logger.error(f"[SERVICE_FALLBACK] session_id={s.session_id} reason={reason} clip={'yes' if pcm else 'missing'} transfer={can_transfer}")
        self._emit_assistant_transcript(text, turn_id=turn_id, generation_id=gen_id, language=lang)
        if pcm:
            await self.queues.tts_in_queue.put({"delta": text, "turn_id": turn_id, "generation_id": gen_id, "token": None,
                                                "source": "system", "cached_pcm": pcm})
            await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": gen_id, "token": None})
            await asyncio.sleep(len(pcm) / 32000.0 + 0.3)
        if can_transfer:
            import datetime
            s.record_handoff_requested(role="human", department="support", reason=f"service_unavailable:{reason}", confidence=1.0)
            self._emit_event(SessionEvent(
                event=EventType.HANDOFF_REQUESTED, session_id=s.session_id, turn_id=turn_id, generation_id=gen_id,
                data={"call_id": s.call_id, "organization_id": s.organization_id, "agent_id": s.agent_id,
                      "requested_role": "human", "requested_department": "support",
                      "reason": f"service_unavailable:{reason}", "confidence": 1.0,
                      "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat()}))
        else:
            s.end_call_after_reply = True

    async def _prewarm_providers(self):
        """Asynchronously pre-warm persistent HTTP/2 and WebSocket connections in the background without blocking greeting."""
        try:
            session_lang = getattr(self.session, "preferred_language", None) or getattr(self.session, "language", None) or "en-IN"
            tasks = []
            if hasattr(self.stt_provider, "prewarm"):
                tasks.append(self.stt_provider.prewarm())
            if hasattr(self.llm_provider, "prewarm"):
                tasks.append(self.llm_provider.prewarm())
            if hasattr(self.tts_provider, "prewarm"):
                tasks.append(self.tts_provider.prewarm())
            if hasattr(self.tts_provider, "prewarm_ws"):
                tasks.append(self.tts_provider.prewarm_ws(language_code=session_lang))
            if self._stt_session and hasattr(self._stt_session, "prewarm"):
                if getattr(self.session, "language_selection_complete", False) and session_lang in ("en-IN", "hi-IN", "te-IN"):
                    self._stt_session.language_code = session_lang
                tasks.append(self._stt_session.prewarm())
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

            # The greeting worker alone owns lookup and synthesis for this session.
        except Exception as e:
            logger.debug(f"Provider prewarm notice: {e}")

    async def stop(self):
        """Stop engine and cancel background worker tasks."""
        self._running = False
        self.session.is_active = False
        self.session.is_disconnected = True
        self.session.close()
        self._cancel_active_llm_task("Engine stopped")
        if self.ambience_controller:
            self.ambience_controller.stop()
        elif self.ambience_mixer:
            self.ambience_mixer.reset(reset_cursor=True)
        self.queues.flush_output_queues()

        for task in self._tasks:
            if not task.done():
                task.cancel()

        if self._stt_session:
            try:
                await self._stt_session.close()
            except Exception as e:
                logger.debug(f"Error closing STT session: {e}")

        if hasattr(self.tts_provider, "close"):
            try:
                await self.tts_provider.close()
            except Exception as e:
                logger.debug(f"Error closing TTS provider: {e}")

        if hasattr(self.llm_provider, "close"):
            try:
                await self.llm_provider.close()
            except Exception as e:
                logger.debug(f"Error closing LLM provider: {e}")

        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        logger.info(
            f"[CALL_END] session_id={self.session.session_id} TTS_CANCELLED=True LLM_CANCELLED=True QUEUE_PURGED=True"
        )
        if hasattr(self.session, "log_cost_summary"):
            logger.info(self.session.log_cost_summary(), extra={"session_id": self.session.session_id})
        logger.info(f"Stopped S2S Engine for session {self.session.session_id}", extra={"session_id": self.session.session_id})

    async def push_audio_frame(self, frame: AudioFrame):
        """Entry point for incoming client audio frames."""
        if self._running and self.session.is_active:
            self._inbound_frames_count = getattr(self, "_inbound_frames_count", 0) + 1
            if self._inbound_frames_count == 1 or self._inbound_frames_count % 100 == 0:
                logger.info(f"[INBOUND_AUDIO_FRAME_RECEIVED] session_id={self.session.session_id} frame_count={self._inbound_frames_count} bytes={len(frame.data)}")
            await self.queues.audio_in_queue.put(frame)

    async def _send_initial_language_prompt(self):
        """Synthesize and stream the initial language selection greeting exactly once per call."""
        if getattr(self.session, "greeting_state", GreetingStateEnum.NOT_STARTED) != GreetingStateEnum.NOT_STARTED:
            logger.info(f"[GREETING] Skipping duplicate initial greeting; state is already {getattr(self.session, 'greeting_state', 'UNKNOWN')}", extra={"session_id": self.session.session_id})
            return

        self.session.greeting_state = GreetingStateEnum.PLAYING
        self.session.conversation_state = "GREETING"
        gen_start_ms = time.time() * 1000

        session_lang = getattr(self.session, "preferred_language", None) or getattr(self.session, "language", None) or "en-IN"
        inst = getattr(self.session, "institution_name", None) or getattr(self.session, "business_name", None)
        has_inst = inst and inst not in ("Apex University", "your institution", "our institution", "admissions")
        greeting_text = (
            self.session.get_greeting_text()
            if hasattr(self.session, "get_greeting_text")
            else (
                (f"హలో అండి! మీరు {inst} admissions కి కాల్ చేశారు. చెప్పండి, మీకు ఎలా సహాయం చేయగలను?" if has_inst else "హలో అండి! చెప్పండి, మీకు ఎలా సహాయం చేయగలను?")
                if str(session_lang).startswith("te")
                else (f"Hello! You've reached {inst} admissions. How can I help you today?" if has_inst else "Hello! How can I help you today?")
            )
        )
        if get_settings().is_production:
            hooks.on_greeting_started(self.session, greeting_text)
        logger.info(
            f"[INTERACTION_TRACE] session_id={self.session.session_id} event=GREETING_START text=\"{greeting_text}\"",
            extra={"session_id": self.session.session_id}
        )

        turn = self.session.current_turn
        token = turn.cancellation_token

        try:
            self._emit_event(SessionEvent(
                event=EventType.RESPONSE_START,
                session_id=self.session.session_id,
                turn_id=turn.turn_id,
                generation_id=turn.generation_id
            ))

            self._emit_event(SessionEvent(
                event=EventType.RESPONSE_TEXT_DELTA,
                session_id=self.session.session_id,
                turn_id=turn.turn_id,
                generation_id=turn.generation_id,
                data={"delta": greeting_text}
            ))

            # Fetch from cache or synthesize via TTS provider in session language
            global _GREETING_AUDIO_CACHE
            greeting_speaker = (
                self.tts_provider.resolve_speaker(session_lang)
                if hasattr(self.tts_provider, "resolve_speaker")
                else (getattr(self.tts_provider, "voice_id", None) or getattr(self.tts_provider, "default_speaker", "ishita"))
            )
            greeting_cache_key = f"{greeting_text}:{greeting_speaker}:{session_lang}"
            if getattr(self.tts_provider, "soft_delivery", False):
                greeting_cache_key += f":{self.tts_provider.cache_tag}"
            # Include effective settings in memory keys as well as in filenames.
            memory_key = _greeting_disk_path(greeting_cache_key, self.tts_provider)
            lock = _GREETING_SYNTHESIS_LOCKS.setdefault(memory_key, asyncio.Lock())
            async with lock:
                if memory_key in _GREETING_AUDIO_CACHE and len(_GREETING_AUDIO_CACHE[memory_key]) > 0:
                    pcm_bytes = _GREETING_AUDIO_CACHE[memory_key]
                elif (disk_pcm := _greeting_disk_load(greeting_cache_key, self.tts_provider)):
                    pcm_bytes = disk_pcm
                    _GREETING_AUDIO_CACHE[memory_key] = pcm_bytes
                else:
                    try:
                        pcm_bytes = await self.tts_provider.synthesize_text(greeting_text, language_code=session_lang, speaker=greeting_speaker)
                    except Exception as te:
                        logger.error(f"[GREETING] TTS synthesis failed: {te}")
                        pcm_bytes = None
                    if not pcm_bytes or len(pcm_bytes) == 0:
                        pcm_bytes = AudioFrame.silence(duration_ms=1000, sample_rate=16000).data
                    else:
                        _GREETING_AUDIO_CACHE[memory_key] = pcm_bytes
                        _greeting_disk_save(greeting_cache_key, self.tts_provider, pcm_bytes)

            # Keep flags true until physical playout completes or barge-in clears them.
            self.session.is_greeting_playing = True
            self.session.is_bot_speaking = True
            self.session.active_playback_generation_id = turn.generation_id
            self.session.active_playback_turn_id = turn.turn_id
            turn.state = TurnStateEnum.SPEAKING
            if hasattr(self.session, "arm_playback_interrupt"):
                self.session.arm_playback_interrupt()
            first_audio_ms = time.time() * 1000
            total_greeting_ms = (len(pcm_bytes) / 32.0) if len(pcm_bytes) > 0 else 4500.0
            self.session.playback_estimated_end_time_ms = first_audio_ms + total_greeting_ms

            logger.info(f"[GREETING_AUDIO_STARTED] session_id={self.session.session_id} turn_id={turn.turn_id} gen_id={turn.generation_id} pcm_bytes={len(pcm_bytes)} est_ms={total_greeting_ms:.0f}")
            chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
            speech_frames = chunker.feed(pcm_bytes, smooth_onset=True) + chunker.flush_frames(smooth_tail=True)

            lead_in_frames = []
            if self.ambience_mixer and self.ambience_mixer.is_enabled:
                for i in range(10):
                    cf = self.ambience_mixer.generate_comfort_frame(duration_ms=20, sample_rate=16000, is_final=False, seq=i)
                    cf.generation_id = turn.generation_id
                    cf.turn_id = turn.turn_id
                    cf.language = session_lang
                    lead_in_frames.append(cf)
            elif self.ambience_controller and self.ambience_controller.is_enabled:
                for i in range(10):
                    cf = self.ambience_controller.generate_comfort_frame(duration_ms=20, sample_rate=16000, seq=i)
                    cf.generation_id = turn.generation_id
                    cf.turn_id = turn.turn_id
                    cf.language = session_lang
                    lead_in_frames.append(cf)

            all_greeting_frames = speech_frames if getattr(self.tts_provider, "soft_delivery", False) else lead_in_frames + speech_frames
            total_g_count = len(all_greeting_frames)

            for idx, frame in enumerate(all_greeting_frames):
                if token.is_cancelled or not self.session.is_greeting_playing or self.session.is_generation_cancelled(turn.generation_id):
                    logger.info(f"[GREETING] Interrupted during audio playback gen={turn.generation_id}", extra={"session_id": self.session.session_id})
                    break

                frame.seq = idx
                frame.generation_id = turn.generation_id
                frame.turn_id = turn.turn_id
                frame.language = session_lang
                frame.is_speech = True if idx >= len(lead_in_frames) else False
                frame.is_final = (idx == total_g_count - 1)

                while hasattr(self, "_outbound_scheduler_task") and self._outbound_scheduler_task and not self._outbound_scheduler_task.done() and self.queues.audio_out_queue.qsize() > 50:
                    if token.is_cancelled or not self.session.is_greeting_playing or self.session.is_generation_cancelled(turn.generation_id):
                        break
                    await asyncio.sleep(0.015)

                if token.is_cancelled or not self.session.is_greeting_playing or self.session.is_generation_cancelled(turn.generation_id):
                    break

                try:
                    self.queues.audio_out_queue.put_nowait(frame)
                except asyncio.QueueFull:
                    pass

            if hasattr(self, "_outbound_scheduler_task") and self._outbound_scheduler_task and not self._outbound_scheduler_task.done():
                while self._running and not self.queues.audio_out_queue.empty():
                    if token.is_cancelled or not self.session.is_greeting_playing or self.session.is_generation_cancelled(turn.generation_id):
                        break
                    await asyncio.sleep(0.020)

            completed = not token.is_cancelled and self.session.is_greeting_playing and not self.session.is_generation_cancelled(turn.generation_id)
            if get_settings().is_production:
                hooks.on_greeting_finished(self.session, completed=completed)
            if completed:
                self.session.append_message(role="assistant", content=greeting_text)
                total_duration_ms = (time.time() * 1000) - gen_start_ms
                logger.info(f"[GREETING_AUDIO_COMPLETED] session_id={self.session.session_id} turn_id={turn.turn_id} duration_ms={total_duration_ms:.1f}")
                self._emit_assistant_transcript(
                    greeting_text,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id,
                    language=session_lang,
                    turn_index=0,
                )
                self._emit_event(SessionEvent(
                    event=EventType.RESPONSE_END,
                    session_id=self.session.session_id,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id,
                    data={"is_initial_greeting": True, "greeting_duration_ms": total_duration_ms, "ttfb_ms": first_audio_ms - gen_start_ms}
                ))

            # If caller already barged in during greeting playout or is currently in candidate onset, do NOT reset turn or rotate
            if self.session.current_turn and (
                getattr(self.session.current_turn, "is_post_barge_in", False)
                or getattr(self.session.current_turn, "barge_in_handled", False)
                or self.session.current_turn.state == TurnStateEnum.LISTENING_AFTER_BARGE_IN
                or getattr(self.turn_manager, "_barge_in_stage", "IDLE") in ("CANDIDATE", "CONFIRMED")
                or len(getattr(self.turn_manager, "barge_in_pre_buffer", b"")) > 0
                or getattr(self.turn_manager, "_barge_in_bucket", 0) > 0
            ):
                logger.info(f"[GREETING] Caller already barged in or candidate onset active during greeting; preserving active barge-in turn {self.session.current_turn.turn_id}")
                self.session.greeting_state = GreetingStateEnum.COMPLETED
                self.session.is_greeting_playing = False
                self.session.is_bot_speaking = False
                self.session.active_playback_generation_id = None
                self.session.active_playback_turn_id = None
                return

            self.session.greeting_state = GreetingStateEnum.COMPLETED
            self.session.conversation_state = "WAITING_FOR_LANGUAGE"
            self.session.user_has_floor = True
            if hasattr(self.vad_provider, "reset"):
                self.vad_provider.reset()
            self.turn_manager.reset()
            new_turn = self.session.start_new_turn(reason="Greeting finished, awaiting user language choice")
            new_turn.state = TurnStateEnum.LISTENING

            # Signal client that interaction and microphone capture can begin cleanly
            self._emit_event(SessionEvent(
                event="session.interaction_ready",
                session_id=self.session.session_id,
                turn_id=new_turn.turn_id,
                data={"state": "WAITING_FOR_LANGUAGE", "ready_for_user": True}
            ))
            logger.info(
                f"[INTERACTION_TRACE] session_id={self.session.session_id} event=GREETING_COMPLETE listening_open=True",
                extra={"session_id": self.session.session_id}
            )

            # Playout has been queued to Gateway and Exotel.
            # Keep is_greeting_playing = True and is_bot_speaking = True during physical playout
            # so caller speech takes the greeting barge-in path until playback physically completes.
            now_ms = time.time() * 1000
            est_end = float(self.session.playback_estimated_end_time_ms or 0.0)
            if est_end <= now_ms + 50.0:
                self.session.is_greeting_playing = False
                self.session.is_bot_speaking = False
                self.session.active_playback_generation_id = None
                self.session.active_playback_turn_id = None
            else:
                self.session.mark_playback_finished(force=False)

        except Exception as e:
            self.session.is_greeting_playing = False
            self.session.greeting_state = GreetingStateEnum.COMPLETED
            self.session.conversation_state = "WAITING_FOR_LANGUAGE"
            self.session.user_has_floor = True
            if hasattr(self.vad_provider, "reset"):
                self.vad_provider.reset()
            self.turn_manager.reset()
            turn = self.session.start_new_turn(reason="Greeting exception recovery, awaiting user language choice")
            turn.state = TurnStateEnum.LISTENING
            logger.error(f"Failed to play initial greeting: {e}. Recovering to LISTENING state.", extra={"session_id": self.session.session_id})

    async def _vad_worker(self):
        """Reads audio frames from audio_in_queue, runs VAD, manages turn transitions."""
        current_speech_audio = bytearray()
        pre_speech_ring_buffer: collections.deque[bytes] = collections.deque(maxlen=25)
        
        frame_count = 0
        while self._running and self.session.is_active:
            try:
                frame = await self.queues.audio_in_queue.get()
            except asyncio.CancelledError:
                break

            frame_count += 1
            if getattr(self.session, "is_expired", False):
                logger.info(f"[SESSION_TIMEOUT] Session {self.session.session_id} exceeded max duration limit ({self.session.max_call_duration_seconds}s)")
                self.session.is_active = False
                break

            pre_speech_ring_buffer.append(frame.data)
            now_ms = time.time() * 1000
            playing = bool(
                getattr(self.session, "is_bot_speaking", False)
                or getattr(self.session, "is_greeting_playing", False)
                or getattr(self.session, "active_playback_generation_id", None)
                or now_ms < float(getattr(self.session, "playback_estimated_end_time_ms", 0.0) or 0.0)
            )
            outbound_ref = None
            if playing and self._outbound_ref_buffer:
                outbound_ref = np.concatenate(list(self._outbound_ref_buffer))
            elif not playing and self._outbound_ref_buffer:
                if time.monotonic() - getattr(self, "_last_speech_out_mono", 0.0) <= 0.8:
                    outbound_ref = np.concatenate(list(self._outbound_ref_buffer))   # echo tail still arriving
                else:
                    self._outbound_ref_buffer.clear()
            try:
                vad_res = await self.vad_provider.is_speech(frame, outbound_ref=outbound_ref, playback_active=playing)
            except TypeError:
                try:
                    vad_res = await self.vad_provider.is_speech(frame, outbound_ref=outbound_ref)
                except TypeError:
                    vad_res = await self.vad_provider.is_speech(frame)

            if os.getenv("ECHO_CHECK_V2", "true").lower() != "false":
                if not hasattr(self, "_in_ring"):
                    self._in_ring = collections.deque(maxlen=10)
                try:
                    self._in_ring.append(np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0)
                    feats = getattr(vad_res, "acoustic_features", None)
                    if feats is not None and outbound_ref is not None and len(self._in_ring) == 10:
                        feats.echo_correlation = echo_similarity(np.concatenate(list(self._in_ring)), outbound_ref)
                        feats.is_acoustic_echo = feats.echo_correlation >= float(os.getenv("ECHO_SUSPECT_CORR", "0.40"))
                except Exception:
                    pass

            frame.is_speech = vad_res.is_speech
            if vad_res.is_speech:
                self._last_activity_mono = time.monotonic()
                self._silence_prompts = 0

            rms = float(np.sqrt(np.mean(np.square(frame.to_numpy_float32())))) if len(frame.data) > 0 else 0.0
            acoustic = getattr(vad_res, "acoustic_features", None)
            vocal_rms = float(getattr(acoustic, "vocal_band_rms", rms) or 0.0)
            vocal_ratio = float(getattr(acoustic, "vocal_energy_ratio", 0.0) or 0.0)
            if vad_res.is_speech or vad_res.confidence >= 0.15 or rms >= 0.012 or frame_count % 50 == 0:
                stt_depth = getattr(self._stt_session, "queue_depth", 0) if self._stt_session else 0
                stt_healthy = getattr(self._stt_session, "is_stream_healthy", False) if self._stt_session else False
                logger.info(
                    f"[VAD_FRAME #{frame_count}] is_speech={vad_res.is_speech} conf={vad_res.confidence:.4f} rms={rms:.4f} "
                    f"vocal_rms={vocal_rms:.4f} vocal_ratio={vocal_ratio:.2f} "
                    f"state={self.turn_manager.current_state} user_floor={self.session.user_has_floor} "
                    f"in_q={self.queues.audio_in_queue.qsize()} stt_q={stt_depth} stt_ok={stt_healthy}"
                )

            # State Safety Watchdogs: Ensure session never stays stuck in SPEAKING or PROCESSING
            now_ms = time.time() * 1000
            cur_turn = self.session.current_turn
            if cur_turn:
                if cur_turn.state == TurnStateEnum.SPEAKING:
                    if self.session.is_greeting_playing or getattr(self.session, "greeting_state", None) == GreetingStateEnum.PLAYING:
                        pass
                    else:
                        est_end = float(getattr(self.session, "playback_estimated_end_time_ms", 0.0) or 0.0)
                        if (est_end > 0 and now_ms >= est_end) and not getattr(self.session, "is_synthesizing", False):
                            self.session.mark_playback_finished(force=True)
                elif cur_turn.state == TurnStateEnum.PROCESSING:
                    # Use processing_started_at_ms (set when STT ends) rather than start_time_ms
                    # (set at turn creation, which may be long before the user spoke).
                    # Also skip the watchdog if TTS synthesis is already active — the turn is making
                    # legitimate progress and must not be forcibly interrupted mid-generation.
                    proc_start = getattr(cur_turn, "processing_started_at_ms", 0.0)
                    if proc_start <= 0.0:
                        # No PROCESSING timestamp yet — turn hasn't entered pipeline yet, skip.
                        pass
                    elif getattr(self.session, "is_synthesizing", False):
                        # TTS synthesis is actively generating audio frames, do not interrupt.
                        pass
                    else:
                        proc_age_ms = now_ms - proc_start
                        # Recover from stalled PROCESSING state after 7.0 seconds
                        if proc_age_ms > 7000.0:
                            logger.warning(
                                f"[TURN_WATCHDOG] Turn {cur_turn.turn_id} stuck in PROCESSING for "
                                f"{proc_age_ms:.0f}ms (since PROCESSING start). "
                                f"Force-recovering state to LISTENING."
                            )
                            cur_turn.state = TurnStateEnum.LISTENING
                            self.session.user_has_floor = True
                            self.session.is_bot_speaking = False
                            self.session.active_playback_generation_id = None
                            self.session.conversation_state = "LISTENING"

            transition = self.turn_manager.handle_speech_frame(
                vad_res.is_speech,
                frame_data=frame.data,
                frame_duration_ms=frame.duration_ms,
                vad_confidence=vad_res.confidence,
                acoustic_features=getattr(vad_res, "acoustic_features", None)
            )

            self._track_overlap_speech(vad_res.is_speech, frame.data, transition,
                                       float(getattr(getattr(vad_res, "acoustic_features", None), "echo_correlation", 0.0) or 0.0))

            if transition == "BARGE_IN":
                turn = self.session.current_turn
                turn.is_post_barge_in = True
                turn.barge_in_handled = True
                current_speech_audio.clear()
                if self._stt_session:
                    await self._stt_session.reset(turn_id=turn.turn_id)

                # Append verified interruption speech audio frames (contains pre-roll + initial speech + pause + continuation)
                barge_bytes = bytes(self.turn_manager.barge_in_pre_buffer)
                barge_ms = (len(barge_bytes) / 32.0) if len(barge_bytes) > 0 else 0.0
                logger.info(
                    f"[BARGE_IN_AUDIO_PRESERVED] session_id={self.session.session_id} turn_id={turn.turn_id} "
                    f"barge_bytes={len(barge_bytes)} ({barge_ms:.0f}ms)"
                )
                current_speech_audio.extend(barge_bytes)
                if self._stt_session and barge_bytes:
                    await self._stt_session.push_audio(barge_bytes)
                self.turn_manager.barge_in_pre_buffer.clear()

                now_ms = time.time() * 1000
                logger.info(f"[VAD_SPEECH_STARTED] session_id={self.session.session_id} turn_id={turn.turn_id} barge_in=True")
                self._current_metrics = TurnMetrics(
                    session_id=self.session.session_id,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id,
                    speech_start_time_ms=now_ms,
                    last_caller_frame_time_ms=now_ms
                )
                self._emit_event(SessionEvent(
                    event=EventType.SPEECH_START,
                    session_id=self.session.session_id,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id
                ))

            elif transition == "SPEECH_STARTED":
                current_speech_audio.clear()
                now_ms = time.time() * 1000
                turn = self.session.current_turn
                is_completed_turn = bool(turn.raw_transcript or turn.generated_text)
                if is_completed_turn or turn.cancellation_token.is_cancelled or turn.state in (TurnStateEnum.INTERRUPTED, TurnStateEnum.IDLE, TurnStateEnum.PROCESSING, TurnStateEnum.SPEAKING):
                    turn = self.session.start_new_turn(reason="Speech started for new turn")
                turn.state = TurnStateEnum.LISTENING

                if self._stt_session:
                    await self._stt_session.reset(turn_id=turn.turn_id)
                for pre_b in pre_speech_ring_buffer:
                    current_speech_audio.extend(pre_b)
                    if self._stt_session:
                        await self._stt_session.push_audio(pre_b)
                current_speech_audio.extend(frame.data)
                if self._stt_session:
                    await self._stt_session.push_audio(frame.data)

                logger.info(f"[VAD_SPEECH_STARTED] session_id={self.session.session_id} turn_id={turn.turn_id}")
                self._current_metrics = TurnMetrics(
                    session_id=self.session.session_id,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id,
                    speech_start_time_ms=now_ms,
                    last_caller_frame_time_ms=now_ms
                )
                self._emit_event(SessionEvent(
                    event=EventType.SPEECH_START,
                    session_id=self.session.session_id,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id
                ))

            elif transition == "SPEECH_ENDED":
                now_ms = time.time() * 1000
                if self._current_metrics:
                    self._current_metrics.speech_end_time_ms = now_ms
                    self._current_metrics.turn_end_detected_time_ms = now_ms
                    self._current_metrics.last_caller_frame_time_ms = now_ms

                turn = self.session.current_turn
                turn.state = TurnStateEnum.PROCESSING
                # Stamp the exact moment this turn entered PROCESSING so the watchdog
                # measures actual pipeline latency rather than total turn lifetime.
                turn.processing_started_at_ms = now_ms
                logger.info(f"[VAD_TURN_ENDED] session_id={self.session.session_id} turn_id={turn.turn_id} speech_bytes={len(current_speech_audio)}")
                self._emit_event(SessionEvent(
                    event=EventType.SPEECH_END,
                    session_id=self.session.session_id,
                    turn_id=turn.turn_id,
                    generation_id=turn.generation_id,
                    data={"duration_ms": len(current_speech_audio) / (16 * 2)}
                ))

                # Trigger transcription task for this completed turn
                speech_bytes = bytes(current_speech_audio)
                current_speech_audio.clear()
                
                voiced_ms = getattr(self.turn_manager, "last_finalized_speech_ms", 0.0)
                # Filter out line noise bursts and transient fragments under 20ms of actual voiced speech
                if (voiced_ms > 0 and voiced_ms < 20.0) or len(speech_bytes) < 640:
                    logger.info(f"Ignoring transient noise / sub-threshold sound (voiced={voiced_ms:.0f}ms, bytes={len(speech_bytes)}) — skipping STT/LLM")
                    self.session.current_turn.state = TurnStateEnum.LISTENING
                    self.session.user_has_floor = True
                    continue

                logger.info(
                    f"[TURN {turn.turn_id}]\n"
                    f"speech_start={self._current_metrics.speech_start_time_ms if self._current_metrics else 0:.3f}\n"
                    f"last_speech={now_ms:.3f}\n"
                    f"silence_started={now_ms - self.turn_manager.effective_silence_duration_ms:.3f}\n"
                    f"endpoint_threshold={self.turn_manager.effective_silence_duration_ms:.0f}ms\n"
                    f"endpoint_reached={now_ms:.3f}\n"
                    f"turn_finalized",
                    extra={"session_id": self.session.session_id, "turn_id": turn.turn_id}
                )
                # Dispatch STT immediately so network I/O overlaps with CPU speaker profiling
                asyncio.create_task(self._process_stt_turn(speech_bytes, turn.turn_id, turn.generation_id, turn.cancellation_token))

                # ── Adaptive Speaker Enrollment (overlapped with STT I/O) ──────────
                if not self.session.speaker_profiler.is_enrolled:
                    profile = self.session.speaker_profiler.try_enroll_from_accumulated()
                    if profile is None and speech_bytes:
                        try:
                            pcm_f32 = np.frombuffer(speech_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                            profile = self.session.speaker_profiler.enroll_from_turn_audio([pcm_f32])
                        except Exception:
                            pass

                    if profile is not None:
                        logger.info(
                            f"[SPEAKER_LOCK] Enrolled caller voice on Turn 1: "
                            f"pitch={profile.pitch_f0_hz:.1f}Hz "
                            f"centroid={profile.spectral_centroid_hz:.1f}Hz "
                            f"crest={profile.near_mic_crest_factor:.2f} "
                            f"rms={profile.baseline_rms:.4f}"
                        )
                    else:
                        logger.debug("[SPEAKER_LOCK] Insufficient audio for enrollment — will retry on next turn")
                else:
                    # Continuous Voice Profile Refinement every 5 turns
                    try:
                        turn_num = getattr(self.session, "turn_count", 1)
                        if speech_bytes:
                            pcm_f32 = np.frombuffer(speech_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                            self.session.speaker_profiler.refine_profile(pcm_f32, turn_number=turn_num)
                    except Exception as e:
                        logger.debug(f"[SPEAKER_LOCK] Profile refinement notice: {e}")

            else:
                if self.turn_manager.is_in_speech and self.turn_manager.current_state in (TurnStateEnum.LISTENING, TurnStateEnum.LISTENING_AFTER_BARGE_IN):
                    current_speech_audio.extend(frame.data)
                    # Push speech + up to 2 trailing silence hangover frames (40ms) to STT;
                    # skip pushing dead silence during endpoint countdown so finalize() doesn't drain stale frames.
                    if self._stt_session and (vad_res.is_speech or getattr(self.turn_manager, "_consecutive_silence_frames", 0) <= 2):
                        await self._stt_session.push_audio(frame.data)
                    # Feed enrollment chunks from Turn 1 into the speaker profiler
                    if not self.session.speaker_profiler.is_enrolled and frame.data:
                        try:
                            pcm_f32 = np.frombuffer(frame.data, dtype=np.int16).astype(np.float32) / 32768.0
                            self.session.speaker_profiler.add_enrollment_chunk(pcm_f32, chunk_ms=20.0)
                        except Exception:
                            pass

    async def _process_stt_turn(self, audio_bytes: bytes, turn_id: str, generation_id: str, token: CancellationToken,
                                precomputed_stt=None):
        """Transcribe speech buffer and submit transcript to LLM queue."""
        if token.is_cancelled:
            return

        if self._current_metrics and self._current_metrics.turn_id == turn_id:
            self._current_metrics.stt_start_time_ms = time.time() * 1000

        try:
            # Allow Sarvam Saaras to auto-detect until language is locked, then pin STT language.
            stt_lang = "auto"
            if getattr(self.session, "language_selection_complete", False):
                preferred = self.session.preferred_language or self.session.language
                if preferred in ("en-IN", "hi-IN", "te-IN"):
                    stt_lang = preferred
            elif getattr(self.session, "response_language_policy", None) in ("locked_with_explicit_switch", "strict_locked") \
                    and getattr(self.session, "primary_language", None) in ("en-IN", "hi-IN", "te-IN"):
                stt_lang = self.session.primary_language

            async with asyncio.timeout(3.5):
                if precomputed_stt is not None:
                    stt_res = precomputed_stt
                elif self._stt_session:
                    stt_res = await self._stt_session.finalize(language_code=stt_lang, audio_bytes=audio_bytes, turn_id=turn_id)
                else:
                    stt_res = await self.stt_provider.transcribe_audio(
                        audio_bytes,
                        sample_rate=16000,
                        language_code=stt_lang
                    )

            # Pin STT WebSocket language for subsequent turns once language is locked
            if self._stt_session and hasattr(self._stt_session, "set_language"):
                pin_lang = stt_lang if stt_lang in ("en-IN", "hi-IN", "te-IN") else getattr(stt_res, "language_code", None)
                if pin_lang in ("en-IN", "hi-IN", "te-IN") and getattr(self.session, "language_selection_complete", False):
                    asyncio.create_task(self._stt_session.set_language(pin_lang))
            
            if token.is_cancelled:
                return

            if self._current_metrics and self._current_metrics.turn_id == turn_id:
                now_stt_end = time.time() * 1000
                self._current_metrics.stt_end_time_ms = now_stt_end
                self._current_metrics.final_transcript_time_ms = now_stt_end

            raw_transcript = stt_res.text.strip()
            from app.stt.normalization import normalize_course_transcript
            from app.stt.normalization import apply_stt_corrections
            _cs = (getattr(self.session, "speech_config", None) or {}).get("custom_settings") or {}
            transcript_text = apply_stt_corrections(normalize_course_transcript(raw_transcript, session=self.session),
                                                    _cs.get("stt_corrections") if isinstance(_cs, dict) else None)

            # The caller stopped on "అంటే / కానీ / and..." : they are still thinking. Wait a moment for the rest.
            held = getattr(self, "_held_fragment", None)
            if held and time.time() - held[1] < 6.0 and transcript_text:
                transcript_text = f"{held[0]} {transcript_text}"
                logger.info(f"[TURN_JOINED] joined unfinished sentence: '{transcript_text[:80]}'")
            self._held_fragment = None
            hold_ms = float(os.getenv("TURN_HOLD_MS", "1200"))
            if hold_ms > 0 and transcript_text and ends_unfinished(transcript_text):
                t_hold = time.time() * 1000
                self._held_fragment = (transcript_text, time.time())
                await asyncio.sleep(hold_ms / 1000.0)
                if getattr(self, "_last_speech_start_ms", 0) > t_hold or getattr(self, "_held_fragment", None) is None:
                    logger.info(f"[TURN_HELD] '{transcript_text[:60]}' continues in the next turn")
                    return
                self._held_fragment = None

            # Final transcript deduplication guard per turn_id
            last_dedup = getattr(self.session, "_last_final_stt_turn", None)
            if last_dedup == (turn_id, transcript_text) and transcript_text:
                logger.debug(f"[STT] Duplicate final transcript ignored for turn_id={turn_id}")
                return
            setattr(self.session, "_last_final_stt_turn", (turn_id, transcript_text))

            # Cross-turn guard: speech recognition sometimes re-delivers the same final sentence a few
            # seconds later under a new turn id; answering it again sounds like Maya talks on her own.
            _norm_txt = " ".join(transcript_text.lower().replace(".", " ").replace("?", " ").replace(",", " ").split())
            _prev = getattr(self.session, "_last_final_stt_text", None)
            _now_s = time.time()
            if _norm_txt and _prev and _prev[0] == _norm_txt and (_now_s - _prev[1]) < 15.0 and len(_norm_txt) > 2:
                logger.info(f"[STT_DUPLICATE_IGNORED] Same sentence re-delivered within {(_now_s - _prev[1]):.1f}s; not answering twice: '{transcript_text}'")
                turn = self.session.current_turn
                if turn:
                    self._discarded_turn_ids.add(turn.turn_id)
                    turn.state = TurnStateEnum.LISTENING
                self.session.user_has_floor = True
                return
            setattr(self.session, "_last_final_stt_text", (_norm_txt, _now_s))

            audio_duration_ms = len(audio_bytes) / (16.0 * 2.0)
            if transcript_text != raw_transcript:
                logger.info(f"[STT] Transcribed (normalized): '{transcript_text}' (raw: '{raw_transcript}', detected: {stt_res.language_code}, duration={audio_duration_ms:.0f}ms)")
            else:
                logger.info(f"[STT] Transcribed: '{transcript_text}' (detected: {stt_res.language_code}, duration={audio_duration_ms:.0f}ms)")

            # ── Filler & Passive Backchannel Suppression Guard ─────────────────────────
            # Filter out standalone hesitation fillers ("um", "uh", "hmm", "ante", "ఉమ్", "అంటే")
            # and passive backchannels ("ha", "haa", "హా", "avunu", "yes") unless the assistant
            # just asked a confirmation or yes/no question.
            should_ignore, ignore_reason = is_filler_or_unprompted_backchannel(transcript_text, self.session)
            _since_maya = time.monotonic() - getattr(self, "_last_speech_out_mono", 0.0)
            if not should_ignore and transcript_text and _since_maya <= 2.5:
                _last = self._recent_spoken() or getattr(self.session, "last_response_text", "") or ""
                if _last and split_echo_prefix(transcript_text, self._maya_heard_text(_last, None))[0]:
                    should_ignore, ignore_reason = True, "own_echo_tail"
            if not should_ignore and getattr(self.session.current_turn, "is_post_barge_in", False) and self._last_interrupt:
                _said = self._maya_heard_text(self._turn_answer_text.get(self._last_interrupt.get("turn")) or "",
                                              self._last_interrupt.get("gen"))
                if transcript_text and split_echo_prefix(transcript_text, _said)[0]:
                    should_ignore, ignore_reason = True, "own_echo_after_interrupt"
            if not should_ignore and is_implausible_speech_rate(transcript_text, audio_duration_ms):
                should_ignore, ignore_reason = True, "implausible_speech_rate"
            if not should_ignore and transcript_text and not caller_asked_something(transcript_text) \
                    and self._is_background_level(audio_bytes):
                should_ignore, ignore_reason = True, "background_voice_level"
            if should_ignore:
                logger.info(
                    f"[TURN_IGNORED_FILLER] Transcript '{transcript_text}' suppressed as {ignore_reason}. "
                    f"Silently discarding and returning to LISTENING (no LLM/TTS triggered)."
                )
                self._discarded_turn_ids.add(self.session.current_turn.turn_id)
                self.session.current_turn.state = TurnStateEnum.LISTENING
                self.session.user_has_floor = True
                await self._maybe_resume_interrupted_answer("filler")
                return
            elif ignore_reason == "valid_confirmation":
                logger.info(
                    f"[CONFIRMATION_ACCEPTED] Standalone confirmation '{transcript_text}' accepted "
                    f"in response to assistant question. Processing normally."
                )

            # Check for empty / noise / inaudible transcript
            noise_tokens = {"[noise]", "<silence>", "[applause]", "[laughter]", "[cough]", "[throat-clearing]", "<blank>", "[blank]"}
            is_inaudible = (
                not transcript_text
                or transcript_text.lower() in noise_tokens
                or all(c in " ._-,?!" for c in transcript_text)
            )

            if is_inaudible:
                turn = self.session.current_turn
                voiced_ms = getattr(self.turn_manager, "last_finalized_speech_ms", 0.0)
                logger.info(
                    f"[INAUDIBLE_DISCARDED] Inaudible/empty STT transcript on turn {turn_id} "
                    f"(voiced_ms={voiced_ms:.0f}ms). Silently returning to LISTENING (no LLM/TTS triggered).",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )
                if turn:
                    self._discarded_turn_ids.add(turn.turn_id)
                    turn.state = TurnStateEnum.LISTENING
                self.session.user_has_floor = True
                await self._maybe_resume_interrupted_answer("inaudible")
                return

            # Reset consecutive empty turns counter on any valid transcript
            self.session.consecutive_empty_turns = 0

            # Multi-segment numeric accumulator for phone numbers & structured input
            mode = getattr(self.session, "structured_input_mode", "NORMAL")
            has_digits = DigitNormalizer.has_digit_sequence(transcript_text)
            extracted_num = DigitNormalizer.extract_digits(transcript_text)
            
            other_number = self.session.other_number_turns > 0
            if other_number and not self.session.numeric_segments and 0 < len(extracted_num) < 3 and len(transcript_text.split()) > len(extracted_num):
                pass  # "one minute", "8 గంటలకి": ordinary words while we wait for the number
            elif mode in (StructuredInputMode.PHONE_NUMBER, StructuredInputMode.NUMERIC, "PHONE_NUMBER", "NUMERIC") or (has_digits and self.session.has_pending_numeric_input) or (len(extracted_num) == 10):
                is_complete, resolved_text, updated_segments = NumericTurnAccumulator.handle_segment(
                    session_id=self.session.session_id,
                    current_segments=self.session.numeric_segments,
                    new_transcript=transcript_text,
                    mode=StructuredInputMode.PHONE_NUMBER if mode in (StructuredInputMode.PHONE_NUMBER, "PHONE_NUMBER") or len(extracted_num) == 10 else StructuredInputMode.NUMERIC,
                    target_digits=10
                )
                self.session.numeric_segments = updated_segments

                if not is_complete:
                    logger.info(
                        "Numeric segment buffered; continuing listening for remaining digits",
                        extra={"session_id": self.session.session_id, "turn_id": turn_id}
                    )
                    self.session.current_turn.state = TurnStateEnum.LISTENING
                    return

                # Successfully completed and validated numeric input
                transcript_text = resolved_text
                self.session.structured_input_mode = "NORMAL"
                if len(resolved_text) == 10 and resolved_text.isdigit():
                    if not other_number:  # another person's number is not this caller's
                        self.session.extracted_lead["phone_number"] = resolved_text
                    self.session.other_number_turns = 0
                elif other_number:
                    self.session.other_number_turns -= 1
                    if self.session.other_number_turns > 0:
                        self.session.structured_input_mode = StructuredInputMode.PHONE_NUMBER.value

            compliance_reply = None
            if get_settings().is_production:
                transcript_text, compliance_reply = hooks.process_caller_text(self.session, transcript_text)
            self.session.current_turn.raw_transcript = transcript_text
            from app.conversation.turn_coaching import observe
            observe(self.session, turn_id, transcript_text, audio_bytes)
            self._valid_user_turn_ids.add(self.session.current_turn.turn_id)
            self.session.append_message(role="user", content=transcript_text)

            _k = getattr(self.session.current_turn, "turn_index", None) or getattr(self.session, "turn_count", 1) or 1
            self._turn_k_by_id[turn_id] = _k
            turn_idx = _k * 10
            self._emit_event(SessionEvent(
                event=EventType.TRANSCRIPT_FINAL,
                session_id=self.session.session_id,
                turn_id=turn_id,
                generation_id=generation_id,
                data={
                    "text": transcript_text,
                    "transcript": transcript_text,
                    "speaker": "caller",
                    "turn_index": turn_idx,
                    "language": stt_res.language_code,
                    "confidence": stt_res.confidence,
                    "call_id": self.session.call_id,
                    "session_id": self.session.session_id,
                }
            ))

            # ── ARCHITECTURAL FLOW: STT -> ConversationManager -> FastQueryRouter -> TTS/LLM ──
            # Step 1: Multilingual Human Handoff Intent & Cancellation Detection
            active_lang = self.session.preferred_language or self.session.language or "en-IN"

            if compliance_reply:
                self.session.current_turn.generated_text = compliance_reply
                self.session.current_turn.state = TurnStateEnum.PROCESSING
                self.session.last_response_text = compliance_reply
                self.session.append_message(role="assistant", content=compliance_reply)
                self._emit_assistant_transcript(compliance_reply, turn_id=turn_id, generation_id=generation_id, language=active_lang, defer=True)
                for delta in (compliance_reply, "__EOF__"):
                    await self.queues.tts_in_queue.put({
                        "delta": delta, "turn_id": turn_id, "generation_id": generation_id,
                        "token": token, "source": "compliance"
                    })
                return

            # Check if session is currently awaiting transfer
            if self.session.handoff_state == HandoffStateEnum.AWAITING_TRANSFER:
                if MultilingualHandoffDetector.detect_cancellation(transcript_text):
                    logger.info(f"[HANDOFF] Caller cancelled ongoing transfer on turn {turn_id}", extra={"session_id": self.session.session_id})
                    self.session.record_handoff_cancelled()
                    self.session.handoff_state = HandoffStateEnum.IDLE
                    cancel_ev = SessionEvent(
                        event=EventType.HANDOFF_CANCELLED,
                        session_id=self.session.session_id,
                        turn_id=turn_id,
                        generation_id=generation_id,
                        data={
                            "call_id": self.session.call_id,
                            "reason": "caller_cancelled"
                        }
                    )
                    self._emit_event(cancel_ev)
                    cancel_ack = {
                        "te-IN": "సరేనండి, ట్రాన్స్‌ఫర్ రద్దు చేయబడింది. నేను మీకు ఎలా సహాయపడగలను?",
                        "hi-IN": "ठीक है, ट्रांसफर रद्द कर दिया गया है। मैं आपकी और क्या मदद कर सकती हूँ?",
                        "en-IN": "Sure, I have cancelled the transfer. How else can I help you today?"
                    }.get(active_lang, "Sure, I have cancelled the transfer. How else can I help you today?")
                    
                    turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
                    if turn:
                        turn.generated_text = cancel_ack
                        turn.state = TurnStateEnum.PROCESSING
                    self.session.last_response_text = cancel_ack
                    self.session.append_message(role="assistant", content=cancel_ack)
                    self._emit_event(SessionEvent(
                        event=EventType.RESPONSE_TEXT_DELTA,
                        session_id=self.session.session_id,
                        turn_id=turn_id,
                        generation_id=generation_id,
                        data={"delta": cancel_ack}
                    ))
                    await self.queues.tts_in_queue.put({"delta": cancel_ack, "turn_id": turn_id, "generation_id": generation_id, "token": token, "source": "handoff_cancelled", "is_handoff": True})
                    await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": generation_id, "token": token, "source": "handoff_cancelled", "is_handoff": True})
                    return
                else:
                    logger.info(f"[HANDOFF] Audio ignored during AWAITING_TRANSFER on turn {turn_id}", extra={"session_id": self.session.session_id})
                    if self.session.current_turn:
                        self.session.current_turn.state = TurnStateEnum.IDLE
                    return

            # Check if caller requested handoff or AI escalation is triggered
            if self.session.can_trigger_handoff():
                handoff_det = MultilingualHandoffDetector.detect(
                    text=transcript_text,
                    lang=active_lang,
                    out_of_scope_turns=getattr(self.session, "out_of_scope_turn_count", 0),
                    last_agent_text=getattr(self.session, "last_response_text", None),
                )

                if handoff_det.is_handoff_requested and handoff_det.confidence >= 0.85:
                    logger.info(
                        f"[HANDOFF_TRIGGERED] session={self.session.session_id} role={handoff_det.requested_role} "
                        f"dept={handoff_det.requested_department} reason='{handoff_det.reason}' conf={handoff_det.confidence:.2f}",
                        extra={"session_id": self.session.session_id, "turn_id": turn_id}
                    )
                    self._cancel_active_llm_task("Handoff triggered")
                    self.session.record_handoff_requested(
                        role=handoff_det.requested_role,
                        department=handoff_det.requested_department,
                        reason=handoff_det.reason,
                        confidence=handoff_det.confidence
                    )

                    import datetime
                    iso_now = datetime.datetime.now(datetime.timezone.utc).isoformat()
                    # Emit canonical handoff.requested event
                    handoff_ev = SessionEvent(
                        event=EventType.HANDOFF_REQUESTED,
                        session_id=self.session.session_id,
                        turn_id=turn_id,
                        generation_id=generation_id,
                        data={
                            "call_id": self.session.call_id,
                            "organization_id": self.session.organization_id,
                            "agent_id": self.session.agent_id,
                            "requested_role": handoff_det.requested_role,
                            "requested_department": handoff_det.requested_department,
                            "reason": handoff_det.reason,
                            "confidence": handoff_det.confidence,
                            "timestamp": iso_now
                        }
                    )
                    self._emit_event(handoff_ev)

                    # Synthesize holding announcement
                    hold_text = MultilingualHandoffDetector.get_holding_announcement(handoff_det.requested_role, lang=active_lang)
                    turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
                    if turn:
                        turn.generated_text = hold_text
                        turn.state = TurnStateEnum.PROCESSING
                    self.session.last_response_text = hold_text
                    self.session.append_message(role="assistant", content=hold_text)
                    self._emit_assistant_transcript(hold_text, turn_id=turn_id, generation_id=generation_id, language=active_lang)

                    # Transition state to AWAITING_TRANSFER
                    self.session.record_handoff_acknowledged(hold_media=True)

                    self._emit_event(SessionEvent(
                        event=EventType.RESPONSE_TEXT_DELTA,
                        session_id=self.session.session_id,
                        turn_id=turn_id,
                        generation_id=generation_id,
                        data={"delta": hold_text}
                    ))

                    now_ts = time.time() * 1000
                    if self._current_metrics and self._current_metrics.turn_id == turn_id:
                        self._current_metrics.llm_first_token_time_ms = now_ts
                        self._current_metrics.llm_end_time_ms = now_ts

                    await self.queues.tts_in_queue.put({"delta": hold_text, "turn_id": turn_id, "generation_id": generation_id, "token": token, "source": "handoff", "is_handoff": True})
                    await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": generation_id, "token": token, "source": "handoff", "is_handoff": True})
                    return

                elif handoff_det.is_ambiguous and handoff_det.clarification_prompt and not self._brain_answers_identity():
                    logger.info(f"[HANDOFF_AMBIGUOUS] Asking clarification: '{handoff_det.clarification_prompt}'", extra={"session_id": self.session.session_id, "turn_id": turn_id})
                    self._cancel_active_llm_task("Handoff clarification turn")
                    turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
                    if turn:
                        turn.generated_text = handoff_det.clarification_prompt
                        turn.state = TurnStateEnum.PROCESSING
                    self.session.last_response_text = handoff_det.clarification_prompt
                    self.session.append_message(role="assistant", content=handoff_det.clarification_prompt)
                    self._emit_assistant_transcript(handoff_det.clarification_prompt, turn_id=turn_id, generation_id=generation_id, language=active_lang)
                    self._emit_event(SessionEvent(
                        event=EventType.RESPONSE_TEXT_DELTA,
                        session_id=self.session.session_id,
                        turn_id=turn_id,
                        generation_id=generation_id,
                        data={"delta": handoff_det.clarification_prompt}
                    ))
                    await self.queues.tts_in_queue.put({"delta": handoff_det.clarification_prompt, "turn_id": turn_id, "generation_id": generation_id, "token": token, "source": "clarification", "is_system": True})
                    await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": generation_id, "token": token, "source": "clarification", "is_system": True})
                    return

            # Step 1.5: Check language selection or dynamic mid-call switch
            direct_ack = self.conversation_manager.handle_language_selection_or_switch(
                self.session,
                transcript_text,
                detected_language=stt_res.language_code
            )
            if direct_ack:
                self._cancel_active_llm_task("Language selection/switch turn")
                turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
                if turn:
                    turn.generated_text = direct_ack
                    turn.state = TurnStateEnum.PROCESSING
                self.session.last_response_text = direct_ack
                self.session.append_message(role="assistant", content=direct_ack)
                self._emit_assistant_transcript(direct_ack, turn_id=turn_id, generation_id=generation_id, language=stt_res.language_code)

                logger.info(
                    f"[RESPONSE_OWNERSHIP_TRACE]\n"
                    f"call_id={self.session.call_id or 'none'}\n"
                    f"session_id={self.session.session_id}\n"
                    f"turn_id={turn_id}\n"
                    f"generation_id={generation_id}\n"
                    f"previous_turn_id={self.session.previous_turn_id or 'none'}\n"
                    f"previous_generation_id={self.session.previous_generation_id or 'none'}\n"
                    f"user_transcript=\"{transcript_text}\"\n"
                    f"response_text=\"{direct_ack}\"\n"
                    f"response_generation_count={self.session.turn_count}\n"
                    f"response_source=LANGUAGE_HANDLER",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )

                self._emit_event(SessionEvent(
                    event=EventType.RESPONSE_TEXT_DELTA,
                    session_id=self.session.session_id,
                    turn_id=turn_id,
                    generation_id=generation_id,
                    data={"delta": direct_ack}
                ))

                now_ts = time.time() * 1000
                if self._current_metrics and self._current_metrics.turn_id == turn_id:
                    self._current_metrics.llm_first_token_time_ms = now_ts
                    self._current_metrics.llm_end_time_ms = now_ts

                new_lang = self.session.preferred_language or self.session.language or "en-IN"
                self.session.active_playback_language = new_lang
                await self.queues.tts_in_queue.put({"delta": direct_ack, "turn_id": turn_id, "generation_id": generation_id, "token": token, "language": new_lang})
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": generation_id, "token": token})
                return

            # Step 2: Evaluate FastQueryRouter immediately (bypassing LLM queue)
            query_for_resolution = LanguagePreferenceParser.strip_language_switch_phrases(transcript_text) if self.session.language_selection_complete else transcript_text
            if not query_for_resolution:
                query_for_resolution = transcript_text

            # Step 1.6: WhatsApp Topic Detection & Consent Handling
            if hasattr(self.conversation_manager, "detect_and_record_topics"):
                try:
                    self.conversation_manager.detect_and_record_topics(
                        self.session,
                        query_for_resolution,
                        detected_language=stt_res.language_code
                    )
                except Exception:
                    pass

            whatsapp_ack = None
            if hasattr(self.conversation_manager, "handle_whatsapp_turn"):
                try:
                    wa_res = self.conversation_manager.handle_whatsapp_turn(
                        self.session,
                        query_for_resolution,
                        detected_language=stt_res.language_code
                    )
                    if asyncio.iscoroutine(wa_res) or hasattr(wa_res, "__await__"):
                        whatsapp_ack, whatsapp_topic, consent_decision = await wa_res
                    elif isinstance(wa_res, tuple) and len(wa_res) == 3:
                        whatsapp_ack, whatsapp_topic, consent_decision = wa_res
                except Exception:
                    whatsapp_ack = None

            if whatsapp_ack and isinstance(whatsapp_ack, str):
                self._cancel_active_llm_task("WhatsApp consent/dispatch turn")
                turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
                if turn:
                    turn.generated_text = whatsapp_ack
                    turn.state = TurnStateEnum.PROCESSING
                self.session.last_response_text = whatsapp_ack
                self.session.append_message(role="assistant", content=whatsapp_ack)
                self._emit_assistant_transcript(whatsapp_ack, turn_id=turn_id, generation_id=generation_id, language=stt_res.language_code)

                logger.info(
                    f"[RESPONSE_OWNERSHIP_TRACE]\n"
                    f"call_id={self.session.call_id or 'none'}\n"
                    f"session_id={self.session.session_id}\n"
                    f"turn_id={turn_id}\n"
                    f"generation_id={generation_id}\n"
                    f"previous_turn_id={self.session.previous_turn_id or 'none'}\n"
                    f"previous_generation_id={self.session.previous_generation_id or 'none'}\n"
                    f"user_transcript=\"{transcript_text}\"\n"
                    f"response_text=\"{whatsapp_ack}\"\n"
                    f"response_generation_count={self.session.turn_count}\n"
                    f"response_source=WHATSAPP_HANDLER",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )

                self._emit_event(SessionEvent(
                    event=EventType.RESPONSE_TEXT_DELTA,
                    session_id=self.session.session_id,
                    turn_id=turn_id,
                    generation_id=generation_id,
                    data={"delta": whatsapp_ack}
                ))

                now_ts = time.time() * 1000
                if self._current_metrics and self._current_metrics.turn_id == turn_id:
                    self._current_metrics.llm_first_token_time_ms = now_ts
                    self._current_metrics.llm_end_time_ms = now_ts

                new_lang = self.session.preferred_language or self.session.language or "en-IN"
                self.session.active_playback_language = new_lang
                await self.queues.tts_in_queue.put({"delta": whatsapp_ack, "turn_id": turn_id, "generation_id": generation_id, "token": token, "language": new_lang})
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": generation_id, "token": token})
                return

            router_t0 = time.time() * 1000
            complexity, fast_resp = await FastQueryRouter.route_and_resolve_fast_path(
                session=self.session,
                user_text=query_for_resolution,
                rag_provider=self.conversation_manager.rag_provider
            )
            router_elapsed = (time.time() * 1000) - router_t0

            if fast_resp:
                # ── FAST ROUTER HIT: Preempt any active LLM generation & dispatch directly to TTS/audio ──
                self._cancel_active_llm_task("Preempted by FastQueryRouter hit")

                # Natural WhatsApp offer check: if user asked about a specific topic and consent has not yet been offered
                if hasattr(self.conversation_manager, "should_offer_whatsapp_for_topic") and hasattr(self.conversation_manager, "format_whatsapp_offer"):
                    try:
                        primary_interest = WhatsAppTopicDetector.detect_primary_topic(
                            query_for_resolution,
                            detected_language=self.session.preferred_language or self.session.language or "en-IN"
                        )
                        if primary_interest and self.conversation_manager.should_offer_whatsapp_for_topic(self.session, primary_interest.topic):
                            offer_prompt = self.conversation_manager.format_whatsapp_offer(self.session, primary_interest.topic)
                            fast_resp = f"{fast_resp.strip()} {offer_prompt}"
                    except Exception:
                        pass

                turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
                if turn:
                    turn.generated_text = fast_resp
                    turn.state = TurnStateEnum.PROCESSING
                self.session.last_response_text = fast_resp
                self._turn_answer_text[turn_id] = fast_resp
                self.session.append_message(role="assistant", content=fast_resp)

                policy = getattr(self.session, "response_language_policy", "locked_with_explicit_switch")
                if policy in ("locked_with_explicit_switch", "strict_locked"):
                    active_lang = getattr(self.session, "current_response_language", None) or getattr(self.session, "primary_language", "en-IN")
                    self.session.preferred_language = active_lang
                    self.session.language = active_lang
                else:
                    # Ensure active language matches the generated fast path response script
                    resp_lang = detect_text_language(fast_resp, fallback=self.session.preferred_language or self.session.language or "en-IN")
                    if resp_lang != self.session.preferred_language:
                        self.session.preferred_language = resp_lang
                        self.session.language = resp_lang
                    active_lang = resp_lang
                self._emit_assistant_transcript(fast_resp, turn_id=turn_id, generation_id=generation_id, language=active_lang, defer=True)
                speaker_or_voice = (
                    self.tts_provider.resolve_speaker(active_lang)
                    if hasattr(self.tts_provider, "resolve_speaker")
                    else (getattr(self.tts_provider, "voice_id", None) or getattr(self.tts_provider, "default_speaker", "ishita"))
                )
                cache_key = f"{active_lang}:{speaker_or_voice}:{fast_resp.strip()}"
                cached_pcm = SpeechToSpeechEngine._cached_fast_audio.get(cache_key)

                now_fast = time.time() * 1000
                stt_latency = (
                    (self._current_metrics.stt_end_time_ms or now_fast) - (self._current_metrics.stt_start_time_ms or now_fast)
                    if self._current_metrics and self._current_metrics.turn_id == turn_id else 0.0
                )
                logger.info(
                    f"[EAGER_ROUTER_BYPASS] query='{query_for_resolution}' "
                    f"response='{fast_resp[:80]}{'...' if len(fast_resp) > 80 else ''}' "
                    f"router_ms={router_elapsed:.1f} "
                    f"stt_ms={stt_latency:.0f} "
                    f"cached_audio={'YES (0ms TTS)' if cached_pcm else 'NO (stream_synthesize)'} "
                    f"bypass_llm_queue=TRUE",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )

                logger.info(
                    f"[FAST_ROUTER_HIT] query='{query_for_resolution}' "
                    f"response='{fast_resp[:80]}{'...' if len(fast_resp) > 80 else ''}' "
                    f"complexity={complexity} stt_ms={stt_latency:.0f} "
                    f"llm_ms=0 (bypassed) "
                    f"cached_audio={'YES (0ms TTS)' if cached_pcm else 'NO (stream_synthesize)'} "
                    f"expected_total_ms=~{stt_latency + (0 if cached_pcm else 500):.0f}ms",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )

                logger.info(
                    f"[RESPONSE_OWNERSHIP_TRACE]\n"
                    f"call_id={self.session.call_id or 'none'}\n"
                    f"session_id={self.session.session_id}\n"
                    f"turn_id={turn_id}\n"
                    f"generation_id={generation_id}\n"
                    f"previous_turn_id={self.session.previous_turn_id or 'none'}\n"
                    f"previous_generation_id={self.session.previous_generation_id or 'none'}\n"
                    f"user_transcript=\"{transcript_text}\"\n"
                    f"query_resolved=\"{query_for_resolution}\"\n"
                    f"response_text=\"{fast_resp}\"\n"
                    f"response_generation_count={self.session.turn_count}\n"
                    f"response_source=FAST_ROUTER",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )

                self._emit_event(SessionEvent(
                    event=EventType.RESPONSE_TEXT_DELTA,
                    session_id=self.session.session_id,
                    turn_id=turn_id,
                    generation_id=generation_id,
                    data={"delta": fast_resp}
                ))

                if self._current_metrics and self._current_metrics.turn_id == turn_id:
                    self._current_metrics.llm_first_token_time_ms = now_fast
                    self._current_metrics.llm_end_time_ms = now_fast
                    self._current_metrics.fast_router_hit = True
                    self._current_metrics.fast_router_latency_ms = router_elapsed

                tts_packet = {
                    "delta": fast_resp,
                    "turn_id": turn_id,
                    "generation_id": generation_id,
                    "token": token,
                    "cached_pcm": cached_pcm,
                    "language": active_lang
                }
                await self.queues.tts_in_queue.put(tts_packet)
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": generation_id, "token": token})
                return

            # Step 3: Cache Miss / Complex Query -> Enqueue to LLM Worker
            enqueued_at_ms = time.time() * 1000
            llm_packet = {
                "text": query_for_resolution,
                "detected_lang": stt_res.language_code,
                "turn_id": turn_id,
                "generation_id": generation_id,
                "token": token,
                "enqueued_at_ms": enqueued_at_ms,
                "router_checked": True,
            }
            await self.queues.llm_in_queue.put(llm_packet)

        except asyncio.TimeoutError:
            logger.error(
                f"[TURN_FAILED] session_id={self.session.session_id} turn_id={turn_id} "
                f"stage=STT reason=timeout error='STT processing exceeded 3.5s deadline'",
                extra={"session_id": self.session.session_id, "turn_id": turn_id}
            )
            turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
            if turn:
                turn.state = TurnStateEnum.LISTENING
            self.session.user_has_floor = True
            self.session.conversation_state = "LISTENING"
            await self._emit_stt_failure_recovery(turn_id, generation_id, token)
            return

        except Exception as e:
            logger.error(
                f"[TURN_FAILED] session_id={self.session.session_id} turn_id={turn_id} "
                f"stage=STT reason=stt_failure error='{e}'",
                extra={"session_id": self.session.session_id, "turn_id": turn_id}
            )
            turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
            if turn:
                turn.state = TurnStateEnum.LISTENING
            self.session.user_has_floor = True
            self.session.conversation_state = "LISTENING"
            await self._emit_stt_failure_recovery(turn_id, generation_id, token)
            return

    async def _emit_stt_failure_recovery(self, turn_id: str, generation_id: str, token: Optional[CancellationToken]):
        """Emit audible recovery prompt when STT fails so caller is never stranded in dead silence."""
        try:
            if token and token.is_cancelled:
                return
            active_lang = self.session.preferred_language or self.session.language or "en-IN"
            stt_fail_prompts = {
                "te-IN": "క్షమించండి, మీ మాట స్పష్టంగా వినిపించలేదు. దయచేసి మళ్ళీ చెప్పగలరా?",
                "hi-IN": "क्षमा करें, आपकी आवाज़ स्पष्ट नहीं आई। कृपया दोबारा बोलें।",
                "en-IN": "I'm sorry, I couldn't hear that clearly. Could you please repeat?"
            }
            recovery_text = stt_fail_prompts.get(active_lang, stt_fail_prompts["en-IN"])
            logger.info(
                f"[STT_RECOVERY_PROMPT] session_id={self.session.session_id} turn_id={turn_id} "
                f"prompt=\"{recovery_text}\""
            )
            self._emit_assistant_transcript(
                recovery_text,
                turn_id=turn_id,
                generation_id=generation_id,
                language=active_lang,
            )
            self._emit_event(SessionEvent(
                event=EventType.RESPONSE_TEXT_DELTA,
                session_id=self.session.session_id,
                turn_id=turn_id,
                generation_id=generation_id,
                data={"delta": recovery_text}
            ))
            await self.queues.tts_in_queue.put({
                "delta": recovery_text,
                "turn_id": turn_id,
                "generation_id": generation_id,
                "token": token,
                "source": "clarification"
            })
            await self.queues.tts_in_queue.put({
                "delta": "__EOF__",
                "turn_id": turn_id,
                "generation_id": generation_id,
                "token": token
            })
        except Exception as e:
            logger.warning(f"Failed to queue STT recovery prompt: {e}")

    SILENCE_CHECK_TEXT = {
        "te-IN": "మనం ఇంకా కనెక్ట్ అయి ఉన్నామా అండి?",
        "hi-IN": "क्या हम अभी भी जुड़े हुए हैं जी?",
        "en-IN": "Are we still connected?",
    }
    SILENCE_GOODBYE_TEXT = {
        "te-IN": "ఇప్పుడు వీలు కాకపోతే ఫర్వాలేదు అండి. మళ్ళీ ఎప్పుడైనా కాల్ చేయండి. ధన్యవాదాలు.",
        "hi-IN": "अभी समय नहीं है तो कोई बात नहीं जी. कभी भी फिर से कॉल कीजिए. धन्यवाद.",
        "en-IN": "No problem if now is not a good time. Please call us again anytime. Thank you.",
    }
    # Used when the agent has a contact number in its settings (custom_settings.contact_number).
    SILENCE_GOODBYE_WITH_NUMBER = {
        "te-IN": "ఇప్పుడు వీలు కాకపోతే ఫర్వాలేదు అండి. ఎప్పుడైనా {number} కి కాల్ చేయండి. ధన్యవాదాలు.",
        "hi-IN": "अभी समय नहीं है तो कोई बात नहीं जी. कभी भी {number} पर कॉल कीजिए. धन्यवाद.",
        "en-IN": "No problem if now is not a good time. You can call us anytime at {number}. Thank you.",
    }

    def _brain_answers_identity(self) -> bool:
        try:
            from app.brain.customers import rules_for
            return rules_for((getattr(self.session, "speech_config", None) or {}).get("custom_settings")).enabled
        except Exception:
            return False

    def _contact_number(self):
        cs = (getattr(self.session, "speech_config", None) or {}).get("custom_settings") or {}
        num = cs.get("contact_number") if isinstance(cs, dict) else None
        return str(num).strip() if num else None

    def _silence_goodbye(self, lang: str) -> str:
        num = self._contact_number()
        if num:
            return self.SILENCE_GOODBYE_WITH_NUMBER.get(lang, self.SILENCE_GOODBYE_WITH_NUMBER["en-IN"]).format(number=num)
        return self.SILENCE_GOODBYE_TEXT.get(lang, self.SILENCE_GOODBYE_TEXT["en-IN"])

    async def _silence_watchdog(self):
        """Gently check on a silent caller instead of leaving dead air. At most two lines per silence."""
        import os
        try:
            wait_s = float(os.getenv("SILENCE_REPROMPT_SECONDS", "10"))
        except ValueError:
            wait_s = 10.0
        if wait_s <= 0:
            return
        self._last_activity_mono = time.monotonic()
        self._silence_prompts = 0
        while self._running and getattr(self.session, "is_active", True):
            await asyncio.sleep(1.0)
            try:
                s = self.session
                if getattr(s, "is_disconnected", False):
                    continue
                # After the second silence line (the goodbye) only the hang-up step below is still needed.
                if self._silence_prompts >= 2 and not getattr(s, "end_call_after_reply", False):
                    continue
                if getattr(s, "greeting_state", None) != GreetingStateEnum.COMPLETED:
                    self._last_activity_mono = time.monotonic()
                    continue
                if getattr(s, "end_call_after_reply", False) and getattr(self, "_end_flag_mono", None) is None:
                    self._end_flag_mono = time.monotonic()
                llm = getattr(self, "_active_llm_task", None)
                busy = (
                    getattr(s, "is_bot_speaking", False)
                    or (llm is not None and not llm.done())
                    or not self.queues.tts_in_queue.empty()
                    or not self.queues.audio_out_queue.empty()
                    or getattr(s, "handoff_state", None) not in (HandoffStateEnum.IDLE, None)
                    or getattr(s, "handoff_requested", False)
                )
                if busy:
                    self._last_activity_mono = time.monotonic()
                    continue
                if getattr(s, "end_call_after_reply", False):
                    # Goodbye has been spoken: hang up after a short quiet moment (or 8 s at most if noise keeps going).
                    flagged = getattr(self, "_end_flag_mono", None)
                    if flagged is None:
                        self._end_flag_mono = flagged = time.monotonic()
                    quiet = time.monotonic() - self._last_activity_mono
                    # Hang up only after the goodbye audio has really gone out and finished (never before it starts).
                    spoke_after_flag = getattr(self, "_last_speech_out_mono", 0.0) > flagged
                    since_audio = time.monotonic() - getattr(self, "_last_speech_out_mono", 0.0)
                    ready = spoke_after_flag and since_audio >= float(os.getenv("HANGUP_AFTER_GOODBYE_S", "0.6"))
                    if (ready or time.monotonic() - flagged >= 15.0) and not getattr(self, "_end_sent", False):
                        self._end_sent = True
                        logger.info(f"[CALL_END_REQUESTED] session_id={s.session_id} after goodbye (quiet {quiet:.1f}s)")
                        self._emit_event(SessionEvent(
                            event=EventType.CALL_END_REQUESTED, session_id=s.session_id,
                            turn_id=s.current_turn.turn_id if s.current_turn else "call_end",
                            generation_id=f"call_end_{int(time.time())}", data={"reason": "agent_goodbye"}))
                    continue
                self._end_flag_mono = None
                if time.monotonic() - self._last_activity_mono < wait_s:
                    continue
                lang = s.current_response_language or s.preferred_language or s.language or "en-IN"
                table = self.SILENCE_CHECK_TEXT if self._silence_prompts == 0 else self.SILENCE_GOODBYE_TEXT
                text = table.get(lang, table["en-IN"]) if table is self.SILENCE_CHECK_TEXT else self._silence_goodbye(lang)
                if table is self.SILENCE_GOODBYE_TEXT:
                    s.end_call_after_reply = True
                self._silence_prompts += 1
                self._last_activity_mono = time.monotonic()
                turn_id = s.current_turn.turn_id if s.current_turn else "silence_check"
                gen_id = f"silence_{self._silence_prompts}_{int(time.time())}"
                logger.info(f"[SILENCE_CHECK] session_id={s.session_id} count={self._silence_prompts} text=\"{text}\"")
                self._emit_assistant_transcript(text, turn_id=turn_id, generation_id=gen_id, language=lang)
                await self.queues.tts_in_queue.put({"delta": text, "turn_id": turn_id, "generation_id": gen_id, "token": None, "source": "system"})
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": gen_id, "token": None})
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.warning(f"[SILENCE_CHECK] skipped: {e}")

    async def _llm_worker(self):
        """Reads cache misses from llm_in_queue, cancels any prior active generation, and runs non-blocking cancellable task."""
        while self._running and self.session.is_active:
            try:
                packet = await self.queues.llm_in_queue.get()
            except asyncio.CancelledError:
                break

            if isinstance(packet, dict):
                user_text = packet["text"]
                turn_id = packet["turn_id"]
                gen_id = packet["generation_id"]
                token = packet["token"]
                detected_lang = packet.get("detected_lang")
                enqueued_at_ms = packet.get("enqueued_at_ms", 0.0)
                router_checked = bool(packet.get("router_checked", False))
            else:
                user_text = packet
                turn_id = self.session.current_turn.turn_id if self.session.current_turn else "unknown"
                gen_id = self.session.current_turn.generation_id if self.session.current_turn else "unknown"
                token = self.session.current_turn.cancellation_token if self.session.current_turn else None
                detected_lang = None
                enqueued_at_ms = 0.0
                router_checked = False

            if enqueued_at_ms > 0:
                queue_wait_ms = (time.time() * 1000) - enqueued_at_ms
                if self._current_metrics and self._current_metrics.turn_id == turn_id:
                    self._current_metrics.llm_queue_wait_ms = queue_wait_ms

            if token and (token.is_cancelled or self.session.is_generation_cancelled(gen_id)):
                logger.info(f"[LLM] Skipping cancelled turn {turn_id} gen {gen_id}")
                if self.session.current_turn and self.session.current_turn.state == TurnStateEnum.PROCESSING:
                    self.session.current_turn.state = TurnStateEnum.IDLE
                self.session.conversation_state = "LISTENING"
                self.session.user_has_floor = True
                continue

            # Cancel previous LLM generation task if still active to prevent head-of-line blocking
            self._cancel_active_llm_task(f"Preempted by new turn {turn_id}")

            # Spawn non-blocking task so _llm_worker loop is immediately responsive to cancellations and queue items
            self._active_llm_task = asyncio.create_task(
                self._safe_process_conversation_turn(user_text, turn_id, gen_id, token, detected_lang, router_checked=router_checked),
                name=f"llm_turn_{turn_id}"
            )

    async def _safe_process_conversation_turn(self, user_text, turn_id, gen_id, token, detected_lang, router_checked: bool = False):
        try:
            await self._process_conversation_turn(user_text, turn_id, gen_id, token, detected_lang, router_checked=router_checked)
        except asyncio.CancelledError:
            logger.info(f"[LLM] Generation cancelled for turn {turn_id}")
            if self.session.current_turn and self.session.current_turn.state == TurnStateEnum.PROCESSING:
                self.session.current_turn.state = TurnStateEnum.IDLE
            self.session.conversation_state = "LISTENING"
            self.session.user_has_floor = True
            # Send EOF sentinel to unblock text_streamer immediately if it was listening for this generation
            try:
                self.queues.tts_in_queue.put_nowait({
                    "delta": "__EOF__",
                    "turn_id": turn_id,
                    "generation_id": gen_id,
                    "token": token
                })
            except Exception:
                pass
        except Exception as e:
            logger.error(f"[TURN_FAILED] session_id={self.session.session_id} turn_id={turn_id} stage=LLM reason=llm_failure error='{e}'", extra={"session_id": self.session.session_id})
            logger.error(f"[LLM] Generation error on turn {turn_id}: {e}", extra={"session_id": self.session.session_id})
            if self.session.current_turn and self.session.current_turn.state == TurnStateEnum.PROCESSING:
                self.session.current_turn.state = TurnStateEnum.IDLE
            self.session.conversation_state = "LISTENING"
            self.session.user_has_floor = True

    async def _process_conversation_turn(
        self,
        user_text: str,
        turn_id: str,
        gen_id: str,
        token: Optional[CancellationToken],
        detected_lang: Optional[str] = None,
        router_checked: bool = False
    ):
        turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == turn_id) else self.session.current_turn
        if turn:
            turn.state = TurnStateEnum.PROCESSING
        now_ms = time.time() * 1000
        logger.info(f"[LLM_TURN_STARTED] session_id={self.session.session_id} turn_id={turn_id} gen_id={gen_id}")
        logger.info(f"[TURN {turn_id}] llm_started={now_ms:.3f}")
        if self._current_metrics and self._current_metrics.turn_id == turn_id:
            self._current_metrics.llm_start_time_ms = now_ms

        self._emit_event(SessionEvent(
            event=EventType.RESPONSE_START,
            session_id=self.session.session_id,
            turn_id=turn_id,
            generation_id=gen_id
        ))

        # NOTE: Language selection/switch was already handled by _process_stt_turn BEFORE
        # enqueueing to llm_in_queue. Queries that reach here are guaranteed domain queries.
        # We skip re-running handle_language_selection_or_switch to prevent double acknowledgments.

        # If user switched language, clean user_text to pass domain query cleanly to FastQueryRouter & LLM
        query_for_resolution = LanguagePreferenceParser.strip_language_switch_phrases(user_text) if self.session.language_selection_complete else user_text
        if not query_for_resolution:
            query_for_resolution = user_text

        # Check for Fast FAQ / Deterministic Verified Query or Goodbye (skip if already checked in _process_stt_turn)
        if router_checked:
            complexity, fast_resp = None, None
        else:
            complexity, fast_resp = await FastQueryRouter.route_and_resolve_fast_path(
                session=self.session,
                user_text=query_for_resolution,
                rag_provider=self.conversation_manager.rag_provider
            )
        if fast_resp:
            if turn:
                turn.generated_text = fast_resp
            self.session.last_response_text = fast_resp
            self._turn_answer_text[turn_id] = fast_resp
            self.session.append_message(role="assistant", content=fast_resp)
            self._emit_assistant_transcript(fast_resp, turn_id=turn_id, generation_id=gen_id, language=active_lang, defer=True)

            # ── FAST ROUTER HIT: Check In-Memory Pre-Cached Audio ─────────────────
            active_lang = self.session.preferred_language or self.session.language or "en-IN"
            speaker_or_voice = (
                self.tts_provider.resolve_speaker(active_lang)
                if hasattr(self.tts_provider, "resolve_speaker")
                else (getattr(self.tts_provider, "voice_id", None) or getattr(self.tts_provider, "default_speaker", "ishita"))
            )
            cache_key = f"{active_lang}:{speaker_or_voice}:{fast_resp.strip()}"
            cached_pcm = SpeechToSpeechEngine._cached_fast_audio.get(cache_key)

            now_fast = time.time() * 1000
            stt_latency = (
                (self._current_metrics.stt_end_time_ms or now_fast) - (self._current_metrics.stt_start_time_ms or now_fast)
                if self._current_metrics and self._current_metrics.turn_id == turn_id else 0.0
            )
            logger.info(
                f"[FAST_ROUTER_HIT] query='{query_for_resolution}' "
                f"response='{fast_resp[:80]}{'...' if len(fast_resp) > 80 else ''}' "
                f"complexity={complexity} stt_ms={stt_latency:.0f} "
                f"llm_ms=0 (bypassed) "
                f"cached_audio={'YES (0ms TTS)' if cached_pcm else 'NO (stream_synthesize)'} "
                f"expected_total_ms=~{stt_latency + (0 if cached_pcm else 500):.0f}ms",
                extra={"session_id": self.session.session_id, "turn_id": turn_id}
            )

            logger.info(
                f"[RESPONSE_OWNERSHIP_TRACE]\n"
                f"call_id={self.session.call_id or 'none'}\n"
                f"session_id={self.session.session_id}\n"
                f"turn_id={turn_id}\n"
                f"generation_id={gen_id}\n"
                f"previous_turn_id={self.session.previous_turn_id or 'none'}\n"
                f"previous_generation_id={self.session.previous_generation_id or 'none'}\n"
                f"user_transcript=\"{user_text}\"\n"
                f"query_resolved=\"{query_for_resolution}\"\n"
                f"response_text=\"{fast_resp}\"\n"
                f"response_generation_count={self.session.turn_count}\n"
                f"response_source=FAST_ROUTER",
                extra={"session_id": self.session.session_id, "turn_id": turn_id}
            )

            self._emit_event(SessionEvent(
                event=EventType.RESPONSE_TEXT_DELTA,
                session_id=self.session.session_id,
                turn_id=turn_id,
                generation_id=gen_id,
                data={"delta": fast_resp}
            ))

            logger.info(f"[LLM_FIRST_TOKEN] session_id={self.session.session_id} turn_id={turn_id} gen_id={gen_id} source=FAST_ROUTER")
            if self._current_metrics and self._current_metrics.turn_id == turn_id:
                now_ts = time.time() * 1000
                self._current_metrics.llm_first_token_time_ms = now_ts
                self._current_metrics.llm_end_time_ms = now_ts

            tts_packet = {
                "delta": fast_resp,
                "turn_id": turn_id,
                "generation_id": gen_id,
                "token": token,
                "cached_pcm": cached_pcm
            }
            await self.queues.tts_in_queue.put(tts_packet)
            await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": gen_id, "token": token})
            return

        try:
            messages = await self.conversation_manager.assemble_llm_messages(self.session, query_for_resolution)
            
            if (token and token.is_cancelled) or self.session.is_generation_cancelled(gen_id):
                if turn and turn.state == TurnStateEnum.PROCESSING:
                    turn.state = TurnStateEnum.IDLE
                self.session.conversation_state = "LISTENING"
                self.session.user_has_floor = True
                return

            first_token = True
            generated_full = []
            markers = ReplyMarkerFilter()
            # Response brain: checks each sentence just before it is voiced (no extra AI call; off unless switched on)
            brain = None
            try:
                from app.brain.customers import rules_for
                from app.brain.refiner import ReplyRefiner
                _brain_rules = rules_for((getattr(self.session, "speech_config", None) or {}).get("custom_settings"))
                if _brain_rules.enabled:
                    brain = ReplyRefiner.from_messages(
                        messages, self.session.preferred_language or self.session.language or "en-IN", _brain_rules)
                    brain.no_question = (self.session.last_response_text or "").rstrip().endswith(("?", "？"))
                    brain.previous_reply = self.session.last_response_text or ""
            except Exception as _be:
                logger.warning(f"[BRAIN] disabled for this turn: {_be}")
            spoken_full = []

            async with asyncio.timeout(4.5):
                async for chunk in self.llm_provider.stream_chat(messages, cancellation_token=token):
                    if (token and token.is_cancelled) or self.session.is_generation_cancelled(gen_id):
                        break

                    if first_token and chunk.delta.strip():
                        first_token = False
                        now_tok_ms = time.time() * 1000
                        logger.info(f"[LLM_FIRST_TOKEN] session_id={self.session.session_id} turn_id={turn_id} gen_id={gen_id} ttft_ms={now_tok_ms - now_ms:.1f}")
                        if self._current_metrics and self._current_metrics.turn_id == turn_id:
                            self._current_metrics.llm_first_token_time_ms = now_tok_ms

                    if chunk.delta:
                        if self.session.is_generation_cancelled(gen_id):
                            break
                        clean_delta = markers.feed(chunk.delta)
                        if "[IGNORE]" in markers.seen and not "".join(generated_full).strip():
                            break
                        if not clean_delta:
                            continue
                        # Keep spoken replies short and conversational (hard guard; prompts alone do not hold).
                        out_delta, reply_full = apply_reply_length_guard(
                            "".join(generated_full), clean_delta, max_sentences=self._max_reply_sentences)
                        if out_delta:
                            generated_full.append(out_delta)
                            say = brain.feed(out_delta) if brain else out_delta
                            if say:
                                spoken_full.append(say)
                                self._emit_event(SessionEvent(
                                    event=EventType.RESPONSE_TEXT_DELTA,
                                    session_id=self.session.session_id,
                                    turn_id=turn_id,
                                    generation_id=gen_id,
                                    data={"delta": say}
                                ))
                                # Forward text packet to TTS worker
                                await self.queues.tts_in_queue.put({
                                    "delta": say,
                                    "turn_id": turn_id,
                                    "generation_id": gen_id,
                                    "token": token
                                })
                        if reply_full:
                            logger.info(f"[REPLY_LENGTH_GUARD] turn={turn_id} stopped reply at {len(''.join(generated_full))} chars",
                                        extra={"session_id": self.session.session_id})
                            break

            tail = markers.flush()
            if tail and not (token and token.is_cancelled) and "[IGNORE]" not in markers.seen:
                generated_full.append(tail)
                if not brain:
                    spoken_full.append(tail)
                    await self.queues.tts_in_queue.put({"delta": tail, "turn_id": turn_id, "generation_id": gen_id, "token": token})
                else:
                    brain.feed(tail)
            if brain and not (token and token.is_cancelled) and "[IGNORE]" not in markers.seen:
                rest = brain.flush()
                if rest:
                    spoken_full.append(rest)
                    await self.queues.tts_in_queue.put({"delta": rest, "turn_id": turn_id, "generation_id": gen_id, "token": token})
                if brain.findings:
                    logger.info(f"[BRAIN] turn={turn_id} replaced={len(brain.findings)} kinds={[f.kind for f in brain.findings]}",
                                extra={"session_id": self.session.session_id})
            if "[IGNORE]" in markers.seen and not "".join(generated_full).strip():
                logger.info(f"[REPLY_IGNORE] turn={turn_id} reply was [IGNORE]: not someone talking to Maya; staying quiet",
                            extra={"session_id": self.session.session_id})
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": gen_id, "token": token})
                if turn and turn.state == TurnStateEnum.PROCESSING:
                    turn.state = TurnStateEnum.IDLE
                self.session.conversation_state = "LISTENING"
                self.session.user_has_floor = True
                await self._maybe_resume_interrupted_answer("ignore_marker")
                return
            if "[END_CALL]" in markers.seen and not caller_asked_something(query_for_resolution):
                logger.info(f"[END_CALL_SIGNAL] turn={turn_id} caller is finishing; call ends after this goodbye",
                            extra={"session_id": self.session.session_id})
                self.session.end_call_after_reply = True
            if not (token and token.is_cancelled) and not self.session.is_generation_cancelled(gen_id):
                full_response = "".join(spoken_full) if brain else "".join(generated_full)
                if not full_response.strip():
                    full_response = await self._recover_empty_llm_reply(messages, turn_id, gen_id, token)
                self._turn_answer_text[turn_id] = full_response
                if turn:
                    turn.generated_text = full_response
                self.session.last_response_text = full_response
                self.session.append_message(role="assistant", content=full_response)
                self._emit_assistant_transcript(
                    full_response,
                    turn_id=turn_id,
                    generation_id=gen_id,
                    language=self.session.preferred_language or self.session.language or "en-IN",
                    defer=True,
                )

                logger.info(
                    f"[RESPONSE_OWNERSHIP_TRACE]\n"
                    f"call_id={self.session.call_id or 'none'}\n"
                    f"session_id={self.session.session_id}\n"
                    f"turn_id={turn_id}\n"
                    f"generation_id={gen_id}\n"
                    f"previous_turn_id={self.session.previous_turn_id or 'none'}\n"
                    f"previous_generation_id={self.session.previous_generation_id or 'none'}\n"
                    f"user_transcript=\"{user_text}\"\n"
                    f"response_text=\"{full_response}\"\n"
                    f"response_generation_count={self.session.turn_count}\n"
                    f"response_source=LLM_SARVAM_105B",
                    extra={"session_id": self.session.session_id, "turn_id": turn_id}
                )
                
                # Detect if assistant asked for structured input (e.g. phone number)
                detected_mode = StructuredInputDetector.detect_mode_from_assistant_message(full_response)
                if (
                    detected_mode == StructuredInputMode.PHONE_NUMBER
                    and self.session.call_id
                    and not StructuredInputDetector.asks_for_alternate_number(full_response)
                ):
                    # Phone call: number is known from caller ID, so do not hold the caller to a 1.2 s endpoint.
                    logger.info("[STRUCTURED_INPUT_SKIPPED] caller number known from caller ID; keeping normal endpoint",
                                extra={"session_id": self.session.session_id})
                    detected_mode = StructuredInputMode.NORMAL
                if self.session.call_id and StructuredInputDetector.asks_for_other_number(full_response, user_text):
                    detected_mode = StructuredInputMode.PHONE_NUMBER
                    self.session.other_number_turns = 2
                if detected_mode != StructuredInputMode.NORMAL:
                    self.session.structured_input_mode = detected_mode.value
                    logger.info(f"STRUCTURED_INPUT_START: Mode {detected_mode.value} activated for session", extra={"session_id": self.session.session_id})

                if self._current_metrics and self._current_metrics.turn_id == turn_id:
                    self._current_metrics.llm_end_time_ms = time.time() * 1000
                    self._current_metrics.response_chars = len(full_response)

                # Signal end of text stream to TTS
                await self.queues.tts_in_queue.put({
                    "delta": "__EOF__",
                    "turn_id": turn_id,
                    "generation_id": gen_id,
                    "token": token
                })
            else:
                partial_text = "".join(generated_full).strip()
                if partial_text:
                    if turn:
                        turn.generated_text = partial_text
                    self.session.last_response_text = partial_text
                    self.session.append_message(role="assistant", content=partial_text, interrupted=True)
                    # Saved only if its audio actually started (a reply dropped before speaking is never saved).
                    self._emit_assistant_transcript(
                        partial_text,
                        turn_id=turn_id,
                        generation_id=gen_id,
                        language=self.session.preferred_language or self.session.language or "en-IN",
                        defer=True,
                    )
                    logger.info(
                        f"[INTERRUPTED_HISTORY_PRESERVED] turn_id={turn_id} gen_id={gen_id} "
                        f"retained {len(partial_text)} chars in conversation history: \"{partial_text[:60]}...\"",
                        extra={"session_id": self.session.session_id, "turn_id": turn_id}
                    )
                if turn and turn.state == TurnStateEnum.PROCESSING:
                    turn.state = TurnStateEnum.IDLE
                self.session.conversation_state = "LISTENING"
                self.session.user_has_floor = True

        except asyncio.TimeoutError:
            # LLM exceeded 4.5s budget — log clearly and speak recovery prompt
            logger.error(
                f"[LLM_TIMEOUT] LLM response exceeded 4.5s deadline on turn {turn_id}. "
                f"Triggering localized recovery.",
                extra={"session_id": self.session.session_id, "turn_id": turn_id}
            )
            if turn and turn.state == TurnStateEnum.PROCESSING:
                turn.state = TurnStateEnum.IDLE
            self.session.conversation_state = "LISTENING"
            self.session.user_has_floor = True

            active_lang = self.session.preferred_language or self.session.language or "en-IN"
            timeout_prompts = {
                "te-IN": "క్షమించండి, సర్వర్ నుండి సమాధానం రావడం ఆలస్యమైంది. దయచేసి మళ్ళీ అడగండి.",
                "hi-IN": "क्षमा करें, सर्वर से समय पर जवाब नहीं आया। कृपया दोबारा पूछें।",
                "en-IN": "Sorry, the server is taking too long. Please ask me again."
            }
            recovery_text = timeout_prompts.get(active_lang, timeout_prompts["en-IN"])
            if not (token and token.is_cancelled) and not self.session.is_generation_cancelled(gen_id):
                logger.info(f"[LLM_TIMEOUT_RECOVERY] Speaking timeout recovery: \"{recovery_text}\"")
                self._emit_assistant_transcript(recovery_text, turn_id=turn_id, generation_id=gen_id, language=active_lang)
                await self.queues.tts_in_queue.put({"delta": recovery_text, "turn_id": turn_id, "generation_id": gen_id, "token": token})
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": gen_id, "token": token})

        except Exception as e:
            logger.error(f"[LLM_FAILURE] LLM generation failed on turn {turn_id}: {e}", extra={"session_id": self.session.session_id})
            from app.core import service_health as _sh
            _sh.record_failure(str(e))
            if _sh.is_quota_error(e) or _sh.is_down():
                await self._play_fallback_and_transfer("provider_failed_mid_call")
                return
            if turn and turn.state == TurnStateEnum.PROCESSING:
                turn.state = TurnStateEnum.IDLE
            self.session.conversation_state = "LISTENING"
            self.session.user_has_floor = True

            # Voice recovery prompt: never leave the caller in dead silence!
            active_lang = self.session.preferred_language or self.session.language or "en-IN"
            recovery_prompts = {
                "te-IN": "క్షమించండి, సమాధానం ఇవ్వడంలో కొద్దిగా ఆలస్యం అవుతోంది. దయచేసి మళ్ళీ అడగండి.",
                "hi-IN": "क्षमा करें, सर्वर से जवाब मिलने में समय लग रहा है। कृपया दोबारा पूछें।",
                "en-IN": "Sorry, that took a bit longer than expected. Could you please ask again?"
            }
            recovery_text = recovery_prompts.get(active_lang, recovery_prompts["en-IN"])
            if not (token and token.is_cancelled) and not self.session.is_generation_cancelled(gen_id):
                logger.info(f"[LLM_RECOVERY] Emitting recovery prompt to TTS on turn {turn_id}: \"{recovery_text}\"")
                self._emit_assistant_transcript(recovery_text, turn_id=turn_id, generation_id=gen_id, language=active_lang)
                await self.queues.tts_in_queue.put({"delta": recovery_text, "turn_id": turn_id, "generation_id": gen_id, "token": token})
                await self.queues.tts_in_queue.put({"delta": "__EOF__", "turn_id": turn_id, "generation_id": gen_id, "token": token})

    async def _maybe_resume_interrupted_answer(self, reason: str) -> bool:
        """A barge-in turn was discarded as filler/noise. If it cut off a complete answer early, say it again."""
        intr, self._last_interrupt = self._last_interrupt, None
        cur = self.session.current_turn
        if not intr or cur is None or not getattr(cur, "is_post_barge_in", False):
            return False
        now_ms = time.time() * 1000
        text = (self._turn_answer_text.get(intr["turn"]) or "").strip()
        first_audio = self._turn_first_audio_ms.get(intr["turn"])
        played_ms = (intr["at"] - first_audio) if first_audio else 0.0
        if not text or now_ms - intr["at"] > 5000.0 or played_ms > 2500.0:
            logger.info(f"[FALSE_BARGE_IN_NO_RESUME] reason={reason} has_text={bool(text)} age_ms={now_ms - intr['at']:.0f} played_ms={played_ms:.0f}",
                        extra={"session_id": self.session.session_id})
            return False
        if intr["turn"] in self._resumed_turns:
            logger.info(f"[FALSE_BARGE_IN_NO_RESUME] reason={reason} already resumed once for {intr['turn']}",
                        extra={"session_id": self.session.session_id})
            return False
        self._resumed_turns.add(intr["turn"])
        # Start again from the sentence that was cut, not from the beginning.
        heard_chars = len(played_part(text, intr.get("played_ms") or played_ms))
        starts = [0] + [m.end() for m in re.finditer(r"[.!?।]\s+", text)]
        start = max([s for s in starts if s <= heard_chars] or [0])
        text = text[start:].strip() or text
        logger.info(f"[FALSE_BARGE_IN_RESUME] reason={reason} interrupted_turn={intr['turn']} played_ms={played_ms:.0f} chars={len(text)}",
                    extra={"session_id": self.session.session_id})
        for delta in (text, "__EOF__"):
            await self.queues.tts_in_queue.put({"delta": delta, "turn_id": cur.turn_id, "generation_id": cur.generation_id,
                                                "token": cur.cancellation_token, "source": "system_message"})
        return True

    async def _recover_empty_llm_reply(self, messages, turn_id: str, gen_id: str, token) -> str:
        """The LLM stream finished with no text. Retry once (non-streaming), else speak a short clarification."""
        stats = getattr(self.llm_provider, "last_stream_stats", None)
        logger.warning(
            f"[LLM_EMPTY_RESPONSE] turn={turn_id} gen={gen_id} stream_stats={stats}. Retrying once.",
            extra={"session_id": self.session.session_id, "turn_id": turn_id},
        )
        text = ""
        try:
            resp = await asyncio.wait_for(self.llm_provider.generate_chat(messages), timeout=3.0)
            text = (getattr(resp, "content", "") or "").strip()
        except Exception as exc:
            logger.warning(f"[LLM_EMPTY_RETRY_FAILED] turn={turn_id}: {exc}", extra={"session_id": self.session.session_id})
        source = "retry"
        if not text:
            lang = self.session.preferred_language or self.session.language or "en-IN"
            text = empty_reply_fallback_text(lang)
            source = "fallback"
        logger.info(f"[LLM_EMPTY_RECOVERED] turn={turn_id} gen={gen_id} source={source} chars={len(text)}",
                    extra={"session_id": self.session.session_id})
        if not (token and token.is_cancelled) and not self.session.is_generation_cancelled(gen_id):
            await self.queues.tts_in_queue.put({"delta": text, "turn_id": turn_id, "generation_id": gen_id, "token": token})
        return text

    async def _resolve_superseding_turn(self, item_turn_id: str, item_gen_id: str, timeout_s: float = 4.0) -> bool:
        """Decide whether an answer for an earlier caller turn may still play after a newer sound started a turn.

        Returns True (play) when the newer turn was discarded as noise/filler or no longer exists, False (drop)
        when the newer turn produced a real transcript or the answer was cancelled. Decision is cached per generation.
        """
        cached = self._tts_gate_decisions.get(item_gen_id)
        if cached is not None:
            return cached
        deadline = time.monotonic() + timeout_s
        allow, reason = False, "timeout"
        item_ts = _turn_ts(item_turn_id)
        while time.monotonic() < deadline:
            if self.session.is_generation_cancelled(item_gen_id):
                allow, reason = False, "cancelled"
                break
            if any(_turn_ts(t) > item_ts for t in self._valid_user_turn_ids):
                allow, reason = False, "newer_turn_has_question"
                break
            cur = self.session.current_turn
            if cur is None or cur.turn_id == item_turn_id:
                allow, reason = True, "no_newer_turn"
                break
            if cur.turn_id in self._discarded_turn_ids:
                allow, reason = True, "newer_turn_discarded"
                break
            caller_speaking = float(getattr(self.turn_manager, "_total_turn_speech_ms", 0.0) or 0.0) > 0.0
            if (
                cur.state != TurnStateEnum.PROCESSING
                and not caller_speaking
                and any(_turn_ts(t) > item_ts for t in self._discarded_turn_ids)
            ):
                allow, reason = True, "newer_sound_discarded_now_idle"
                break
            await asyncio.sleep(0.05)
        self._tts_gate_decisions[item_gen_id] = allow
        logger.info(
            f"[TTS_GATE_SUPERSEDE] turn={item_turn_id} gen={item_gen_id} decision={'PLAY' if allow else 'DROP'} reason={reason}",
            extra={"session_id": self.session.session_id},
        )
        return allow

    def _apply_speech_rate_change(self) -> None:
        """Caller asked Maya to speak slower/faster: adjust this call's voice speed (bounded) once per request."""
        change = getattr(self.session, "speech_rate_change", 0)
        if not change:
            return
        self.session.speech_rate_change = 0
        tts = self.tts_provider
        try:
            if getattr(tts, "telugu_pace", None) is not None:
                tts.telugu_pace = round(min(1.5, max(1.0, float(tts.telugu_pace) + 0.2 * change)), 2)
            if getattr(tts, "pace", None) is not None:
                tts.pace = round(min(1.5, max(0.9, float(tts.pace) + 0.15 * change)), 2)
            if getattr(tts, "hindi_pace", None) is not None:
                tts.hindi_pace = round(min(1.5, max(0.9, float(tts.hindi_pace) + 0.15 * change)), 2)
            self.session.speech_pace_overridden = True
            logger.info(f"[SPEECH_RATE] session_id={self.session.session_id} change={change} "
                        f"telugu_pace={getattr(tts, 'telugu_pace', None)} pace={getattr(tts, 'pace', None)}")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[SPEECH_RATE] could not apply: {exc}")

    def _mark_generation_playing(self, gen_id: Optional[str]) -> None:
        if not gen_id:
            return
        self._gens_playing.add(gen_id)
        pending = self._pending_agent_lines.pop(gen_id, None)
        if pending:
            self._send_agent_line(*pending)

    async def _wait_for_reply_floor(self, item_turn_id: str) -> None:
        """Never start a reply sooner than REPLY_MIN_DELAY_MS after the caller stopped (same for every language and
        for saved phrases). Logs the real gap the caller hears."""
        m = self._current_metrics
        if not (m and m.turn_id == item_turn_id and (m.speech_end_time_ms or 0) > 0):
            return
        try:
            floor = float(__import__("os").getenv("REPLY_MIN_DELAY_MS", "500"))
        except ValueError:
            floor = 500.0
        wait = floor - (time.time() * 1000 - m.speech_end_time_ms)
        if 0 < wait <= floor:
            await asyncio.sleep(wait / 1000.0)
        logger.info(f"[REPLY_GAP] session_id={self.session.session_id} turn_id={item_turn_id} "
                    f"gap_ms={time.time() * 1000 - m.speech_end_time_ms:.0f} lang={getattr(self.session, 'language', '')}")

    async def _tts_worker(self):
        """Reads text chunks from tts_in_queue, synthesizes audio frames, and pushes to audio_out_queue."""
        while self._running and self.session.is_active:
            try:
                item = await self.queues.tts_in_queue.get()
            except asyncio.CancelledError:
                break

            self._apply_speech_rate_change()
            if isinstance(item, dict):
                initial_chunk = item["delta"]
                item_turn_id = item["turn_id"]
                item_gen_id = item["generation_id"]
                token = item["token"]
            else:
                initial_chunk = item
                item_turn_id = self.session.current_turn.turn_id if self.session.current_turn else "unknown"
                item_gen_id = self.session.current_turn.generation_id if self.session.current_turn else "unknown"
                token = self.session.current_turn.cancellation_token if self.session.current_turn else None

            if (token and token.is_cancelled) or initial_chunk == "__EOF__":
                continue

            # ── Pre-TTS Safety Gate: Do not synthesize if call ended, cancelled, or barged in ──
            if (
                not self.session.is_active
                or getattr(self.session, "is_disconnected", False)
                or (token and token.is_cancelled)
                or self.session.is_generation_cancelled(item_gen_id)
                or (self.session.current_turn and self.session.current_turn.state == TurnStateEnum.LISTENING_AFTER_BARGE_IN)
            ):
                if getattr(self.session, "is_disconnected", False):
                    self.session.tts_after_disconnect_count += 1
                elif self.session.current_turn and self.session.current_turn.state == TurnStateEnum.LISTENING_AFTER_BARGE_IN:
                    self.session.tts_after_barge_in_count += 1
                else:
                    self.session.tts_cancelled_count += 1
                logger.info(f"[TTS_GUARD] Aborted TTS synthesis for inactive/cancelled turn={item_turn_id} gen={item_gen_id}")
                continue

            # ── Strict TTS Safety Gate ───────────────────────────────────────────────
            # Before every TTS request verify:
            #   user_turn_is_valid == True OR explicit_system_message == True
            #   OR initial_greeting == True OR confirmed_handoff_message == True
            # Otherwise: DO NOT SYNTHESIZE.
            turn = self.session.current_turn
            own_turn_allowed = False
            if (
                turn is not None
                and turn.turn_id != item_turn_id
                and item_turn_id in self._valid_user_turn_ids
            ):
                # The answer belongs to an earlier valid caller turn, but a newer sound opened a new turn.
                # Wait briefly: play the answer if that sound is discarded as noise/filler, drop it if the
                # caller actually asked something new (that turn gets its own answer).
                if await self._resolve_superseding_turn(item_turn_id, item_gen_id):
                    own_turn_allowed = True
                else:
                    continue
            raw_transcript = getattr(turn, "raw_transcript", None) if turn else None
            _noise_tokens = {"[noise]", "<silence>", "[applause]", "[laughter]", "[cough]", "[throat-clearing]", "<blank>", "[blank]"}
            user_turn_is_valid = bool(
                raw_transcript
                and raw_transcript.strip()
                and raw_transcript.strip().lower() not in _noise_tokens
                and not all(c in " ._-,?!" for c in raw_transcript.strip())
            ) or own_turn_allowed
            is_initial_greeting = bool(
                str(item_turn_id).startswith("greeting_")
                or str(item_turn_id) == "turn_greeting"
                or (isinstance(item, dict) and item.get("source") == "initial_greeting")
                or getattr(self.session, "greeting_state", None) == GreetingStateEnum.PLAYING
            )
            is_handoff_msg = bool(
                getattr(self.session, "handoff_state", None) not in (HandoffStateEnum.IDLE, None)
                or (isinstance(item, dict) and (item.get("source") in ("handoff", "handoff_fallback", "handoff_cancelled") or bool(item.get("is_handoff"))))
            )
            is_system_msg = bool(
                isinstance(item, dict) and (item.get("source") in ("system", "system_message", "clarification") or bool(item.get("is_system")))
            )
            is_direct_or_test = bool(
                not isinstance(item, dict) or (isinstance(item, dict) and item.get("source") in ("test", "direct"))
            )

            if not (user_turn_is_valid or is_initial_greeting or is_handoff_msg or is_system_msg or is_direct_or_test):
                logger.warning(
                    f"[TTS_BLOCKED_NO_USER_TURN] Blocked TTS synthesis on turn={item_turn_id} gen={item_gen_id}: "
                    f"user_turn_is_valid={user_turn_is_valid}, is_greeting={is_initial_greeting}, "
                    f"is_handoff={is_handoff_msg}, is_system={is_system_msg}. Aborting TTS.",
                    extra={"session_id": self.session.session_id}
                )
                continue

            tts_source = (
                "initial_greeting" if is_initial_greeting
                else "handoff" if is_handoff_msg
                else "system_message" if is_system_msg
                else "user_turn" if user_turn_is_valid
                else "direct"
            )
            logger.info(
                f"TTS_TRIGGER: source={tts_source} turn_id={item_turn_id} gen_id={item_gen_id} "
                f"transcript=\"{raw_transcript or ''}\"",
                extra={"session_id": self.session.session_id}
            )

            # ── Hard Cost Circuit Breakers ──────────────────────────────────────────
            from app.core.config import get_settings
            _cfg = get_settings()
            if self.session.tts_requests_count >= _cfg.max_tts_requests_per_call:
                logger.error(
                    f"[CRITICAL_TTS_COST_LIMIT] Session exceeded max_tts_requests_per_call ({self.session.tts_requests_count}/{_cfg.max_tts_requests_per_call}). Aborting TTS."
                )
                continue
            if self.session.tts_chars_count >= _cfg.max_tts_chars_per_call:
                logger.error(
                    f"[CRITICAL_TTS_COST_LIMIT] Session exceeded max_tts_chars_per_call ({self.session.tts_chars_count}/{_cfg.max_tts_chars_per_call}). Aborting TTS."
                )
                continue

            turn = self.session.current_turn if (self.session.current_turn and self.session.current_turn.turn_id == item_turn_id) else self.session.current_turn
            if turn:
                turn.state = TurnStateEnum.SPEAKING
                turn.barge_in_handled = False
            self.session.is_bot_speaking = True
            self.session.user_has_floor = False
            self.session.active_playback_generation_id = item_gen_id
            self.session.active_playback_turn_id = item_turn_id
            item_lang = item.get("language") if isinstance(item, dict) else None
            policy = getattr(self.session, "response_language_policy", "locked_with_explicit_switch")
            if policy in ("locked_with_explicit_switch", "strict_locked"):
                playback_lang = getattr(self.session, "current_response_language", None) or getattr(self.session, "primary_language", None) or self.session.preferred_language or "en-IN"
            else:
                # If initial_chunk text is present, verify language matches text script
                detected_chunk_lang = detect_text_language(initial_chunk, fallback=None) if initial_chunk else None
                playback_lang = detected_chunk_lang or item_lang or self.session.preferred_language or self.session.language or "en-IN"
            self.session.preferred_language = playback_lang
            self.session.language = playback_lang
            self.session.active_playback_language = playback_lang
            if hasattr(self.session, "arm_playback_interrupt"):
                self.session.arm_playback_interrupt()

            now_ms = time.time() * 1000
            logger.info(f"[TTS_REQUEST_STARTED] session_id={self.session.session_id} turn_id={item_turn_id} gen_id={item_gen_id} lang={playback_lang}")
            logger.info(f"[TURN {item_turn_id}] tts_started={now_ms:.3f} gen={item_gen_id} lang={playback_lang}")
            if self._current_metrics and self._current_metrics.turn_id == item_turn_id:
                self._current_metrics.tts_start_time_ms = now_ms

            # ── 0.0ms INSTANT DISPATCH FOR PRE-CACHED / DEDUPLICATED AUDIO ────────
            replay_notice = _cfg.is_production and hooks.notice_prefix_needed(self.session, initial_chunk)
            from app.conversation.turn_coaching import delivery, pace_factor
            factor = 1.0 if is_initial_greeting else pace_factor(self.session, item_turn_id, initial_chunk)
            cached_pcm = item.get("cached_pcm") if isinstance(item, dict) else None
            if factor != 1.0 or getattr(self.tts_provider, "soft_delivery", False):
                cached_pcm = None
            if replay_notice:
                initial_chunk = hooks.short_notice_for(self.session) + " " + initial_chunk
                cached_pcm = None
            if factor == 1.0 and not getattr(self.tts_provider, "soft_delivery", False) and not replay_notice and not cached_pcm and isinstance(item, dict) and not getattr(self.session, "speech_pace_overridden", False):
                from app.tts.cache import TTSCacheManager
                speaker_or_voice = (
                    self.tts_provider.resolve_speaker(playback_lang)
                    if hasattr(self.tts_provider, "resolve_speaker")
                    else (getattr(self.tts_provider, "voice_id", None) or getattr(self.tts_provider, "default_speaker", "ishita"))
                )
                cached_pcm = TTSCacheManager.get(initial_chunk, playback_lang, speaker_or_voice)
            if cached_pcm:
                self.session.tts_dedup_hits += 1
                now_cache_hit = time.time() * 1000
                if self._current_metrics and self._current_metrics.turn_id == item_turn_id:
                    if self._current_metrics.tts_first_chunk_received_time_ms is None:
                        self._current_metrics.tts_first_chunk_received_time_ms = now_cache_hit
                    if self._current_metrics.tts_first_audio_time_ms is None:
                        self._current_metrics.tts_first_audio_time_ms = now_cache_hit
                    if self._current_metrics.first_audio_frame_queued_time_ms is None:
                        self._current_metrics.first_audio_frame_queued_time_ms = now_cache_hit
                logger.info(f"[AUDIO_DELIVERY] event=TTS_AUDIO_RECEIVED turn_id={item_turn_id} gen_id={item_gen_id} bytes={len(cached_pcm)} source=DEDUP_CACHE")
                logger.info(f"[TTS_FIRST_AUDIO_RECEIVED] session_id={self.session.session_id} turn_id={item_turn_id} gen_id={item_gen_id} source=DEDUP_CACHE")
                self._turn_first_audio_ms.setdefault(item_turn_id, time.time() * 1000)
                logger.info(f"[TTS_CACHE_DISPATCH] 0.0ms instant dispatch of pre-cached audio ({len(cached_pcm)} bytes) gen={item_gen_id}")
                await self._wait_for_reply_floor(item_turn_id)
                self._mark_generation_playing(item_gen_id)
                chunker = AudioChunker(sample_rate=16000, frame_duration_ms=20)
                all_frames = chunker.feed(cached_pcm) + chunker.flush_frames()
                total_frames = len(all_frames)
                for idx, frame in enumerate(all_frames):
                    if (
                        (token and token.is_cancelled)
                        or self.session.is_generation_cancelled(item_gen_id)
                        or (self.session.active_playback_generation_id is not None and item_gen_id != self.session.active_playback_generation_id)
                    ):
                        logger.info(f"[TTS] Generation cancelled during cached audio dispatch gen={item_gen_id}")
                        break

                    frame.generation_id = item_gen_id
                    frame.turn_id = item_turn_id
                    frame.language = playback_lang
                    frame.is_speech = True
                    frame.is_final = (idx == total_frames - 1)

                    while self.queues.audio_out_queue.qsize() > 50:
                        if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                            break
                        await asyncio.sleep(0.015)

                    if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                        break

                    try:
                        self.queues.audio_out_queue.put_nowait(frame)
                    except asyncio.QueueFull:
                        pass

                # Drain the __EOF__ sentinel from tts_in_queue for this generation
                try:
                    await asyncio.wait_for(self.queues.tts_in_queue.get(), timeout=0.05)
                except Exception:
                    pass

                # Wait while audio_out_queue drains playout
                if hasattr(self, "_outbound_scheduler_task") and self._outbound_scheduler_task and not self._outbound_scheduler_task.done():
                    while self._running and not self.queues.audio_out_queue.empty():
                        if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                            break
                        await asyncio.sleep(0.020)

                if self._current_metrics and self._current_metrics.turn_id == item_turn_id:
                    now_ts = time.time() * 1000
                    self._current_metrics.tts_end_time_ms = now_ts
                    self._current_metrics.turn_completed_time_ms = now_ts
                    self.latency_tracker.record_turn(self._current_metrics)

                logger.info(f"[TURN_COMPLETED] session_id={self.session.session_id} turn_id={item_turn_id} gen_id={item_gen_id}")
                self._emit_event(SessionEvent(
                    event=EventType.RESPONSE_END,
                    session_id=self.session.session_id,
                    turn_id=item_turn_id,
                    generation_id=item_gen_id
                ))
                continue

            # Create an async generator for text arriving in this response cycle
            accumulated_chars = len(initial_chunk)
            max_turn_chars = _cfg.max_tts_chars_per_turn
            self.session.tts_requests_count += 1
            self.session.tts_chars_count += len(initial_chunk)

            async def text_streamer():
                nonlocal accumulated_chars
                yield initial_chunk
                while True:
                    if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                        break
                    try:
                        nxt = await asyncio.wait_for(self.queues.tts_in_queue.get(), timeout=2.5)
                        if isinstance(nxt, dict):
                            nxt_delta = nxt["delta"]
                            nxt_token = nxt.get("token")
                            nxt_gen = nxt.get("generation_id")
                            if (nxt_token and nxt_token.is_cancelled) or self.session.is_generation_cancelled(nxt_gen):
                                if nxt_gen == item_gen_id:
                                    break
                                continue
                            if nxt_gen != item_gen_id:
                                # Re-queue packet for the next generation so it is NOT swallowed
                                await self.queues.tts_in_queue.put(nxt)
                                break
                            if nxt_delta == "__EOF__":
                                break
                            if accumulated_chars + len(nxt_delta) > max_turn_chars:
                                allowed_len = max(0, max_turn_chars - accumulated_chars)
                                if allowed_len > 0:
                                    cut_text = nxt_delta[:allowed_len]
                                    last_space = cut_text.rfind(" ")
                                    if last_space > 0:
                                        cut_text = cut_text[:last_space]
                                    if cut_text:
                                        accumulated_chars += len(cut_text)
                                        self.session.tts_chars_count += len(cut_text)
                                        yield cut_text
                                logger.warning(
                                    f"[TTS_BUDGET_APPLIED] Reached MAX_TTS_CHARS_PER_TURN ({max_turn_chars}). "
                                    f"Safely completed stream for generation {item_gen_id}."
                                )
                                break
                            accumulated_chars += len(nxt_delta)
                            self.session.tts_chars_count += len(nxt_delta)
                            yield nxt_delta
                        else:
                            if nxt == "__EOF__" or (token and token.is_cancelled):
                                break
                            if accumulated_chars + len(nxt) > max_turn_chars:
                                allowed_len = max(0, max_turn_chars - accumulated_chars)
                                if allowed_len > 0:
                                    cut_text = nxt[:allowed_len]
                                    last_space = cut_text.rfind(" ")
                                    if last_space > 0:
                                        cut_text = cut_text[:last_space]
                                    if cut_text:
                                        accumulated_chars += len(cut_text)
                                        self.session.tts_chars_count += len(cut_text)
                                        yield cut_text
                                logger.warning(
                                    f"[TTS_BUDGET_APPLIED] Reached MAX_TTS_CHARS_PER_TURN ({max_turn_chars}). "
                                    f"Safely completed stream for generation {item_gen_id}."
                                )
                                break
                            accumulated_chars += len(nxt)
                            self.session.tts_chars_count += len(nxt)
                            yield nxt
                    except asyncio.TimeoutError:
                        break

            pace_token = delivery.set(factor)
            try:
                self.session.is_synthesizing = True
                first_audio = True
                if hasattr(self.session, "arm_playback_interrupt"):
                    self.session.arm_playback_interrupt()
                tts_stream = self.tts_provider.stream_synthesize(
                    text_stream=text_streamer(),
                    language_code=playback_lang,
                    cancellation_token=token
                ).__aiter__()

                total_frames_emitted = 0

                async with asyncio.timeout(16.0):
                    async for audio_chunk in tts_stream:
                        if (
                            (token and token.is_cancelled)
                            or self.session.is_generation_cancelled(item_gen_id)
                            or (self.session.active_playback_generation_id is not None and item_gen_id != self.session.active_playback_generation_id)
                        ):
                            logger.info(f"[TTS] Generation cancelled during audio streaming gen={item_gen_id}", extra={"session_id": self.session.session_id})
                            break

                        frame = audio_chunk.frame
                        frame.generation_id = item_gen_id
                        frame.turn_id = item_turn_id
                        frame.language = playback_lang
                        frame.is_speech = True
                        frame.is_final = audio_chunk.is_final

                        # Queue backpressure: if audio_out_queue has > 50 frames (~1s of speech), yield to allow scheduler to pop
                        while self._running and self.queues.audio_out_queue.qsize() > 50:
                            if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                                break
                            await asyncio.sleep(0.020)

                        if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                            break

                        total_frames_emitted += 1
                        if first_audio:
                            first_audio = False
                            logger.info(f"[AUDIO_DELIVERY] event=TTS_AUDIO_RECEIVED turn_id={item_turn_id} gen_id={item_gen_id}")
                            now_ms = time.time() * 1000
                            ttfa = (now_ms - self._current_metrics.tts_start_time_ms) if (self._current_metrics and self._current_metrics.tts_start_time_ms) else 0
                            logger.info(f"[TTS_FIRST_AUDIO_RECEIVED] session_id={self.session.session_id} turn_id={item_turn_id} gen_id={item_gen_id} ttfa_ms={ttfa:.1f}")
                            self._turn_first_audio_ms.setdefault(item_turn_id, now_ms)
                            if self._current_metrics and self._current_metrics.turn_id == item_turn_id:
                                self._current_metrics.tts_first_chunk_received_time_ms = now_ms
                                self._current_metrics.tts_first_audio_time_ms = now_ms
                                self._current_metrics.first_audio_frame_queued_time_ms = now_ms
                                self._current_metrics.queue_depth_at_first_audio = self.queues.audio_out_queue.qsize()
                                m = self._current_metrics
                                sp_end = m.speech_end_time_ms or 0
                                tot_ms = now_ms - sp_end if sp_end > 0 else (now_ms - m.tts_start_time_ms if m.tts_start_time_ms else 0)
                                stt_lat = m.stt_latency_ms
                                llm_ttft = m.time_to_first_token_ms
                                tts_ttfa = (now_ms - m.tts_start_time_ms) if m.tts_start_time_ms else 0
                                logger.info(
                                    f"[VOICE_LATENCY] turn_id={item_turn_id} "
                                    f"speech_to_first_audio={tot_ms:.0f}ms "
                                    f"stt={stt_lat:.0f}ms "
                                    f"llm_ttft={llm_ttft:.0f}ms "
                                    f"tts_first_audio={tts_ttfa:.0f}ms"
                                )

                        if total_frames_emitted == 1:
                            # Even pacing: never reply faster than a natural pause after the caller stops.
                            await self._wait_for_reply_floor(item_turn_id)
                            if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                                break
                            self._mark_generation_playing(item_gen_id)

                        if turn:
                            turn.tts_audio_chunks_count += 1

                        try:
                            self.queues.audio_out_queue.put_nowait(frame)
                        except asyncio.QueueFull:
                            pass

                # Playout drain: wait for all enqueued speech frames to be emitted by the outbound scheduler
                if hasattr(self, "_outbound_scheduler_task") and self._outbound_scheduler_task and not self._outbound_scheduler_task.done():
                    while self._running and not self.queues.audio_out_queue.empty():
                        if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                            break
                        await asyncio.sleep(0.020)

                if not (token and token.is_cancelled) and not self.session.is_generation_cancelled(item_gen_id):
                    if replay_notice and total_frames_emitted:
                        hooks.mark_notice_restated(self.session)
                    now_ts = time.time() * 1000
                    if self._current_metrics and self._current_metrics.turn_id == item_turn_id:
                        self._current_metrics.tts_end_time_ms = now_ts
                        self._current_metrics.turn_completed_time_ms = now_ts
                        self.latency_tracker.record_turn(self._current_metrics)

                    logger.info(f"[TURN_COMPLETED] session_id={self.session.session_id} turn_id={item_turn_id} gen_id={item_gen_id}")
                    self._emit_event(SessionEvent(
                        event=EventType.RESPONSE_END,
                        session_id=self.session.session_id,
                        turn_id=item_turn_id,
                        generation_id=item_gen_id,
                        data=self._current_metrics.to_dict() if self._current_metrics else {}
                    ))
                    # Mark generation COMPLETED at synthesizer level
                    if hasattr(self.session, "set_generation_state"):
                        from app.session.state import GenerationLifecycleState
                        self.session.set_generation_state(item_gen_id, GenerationLifecycleState.COMPLETED)

                if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id):
                    if turn:
                        turn.state = TurnStateEnum.INTERRUPTED
                    self.session.is_bot_speaking = False
                    self.session.active_playback_generation_id = None
                    self.session.active_playback_turn_id = None
                    self.session.playback_estimated_end_time_ms = 0.0
                    self.session.user_has_floor = True
                    self.session.conversation_state = "LISTENING"
                else:
                    self.session.mark_playback_finished(force=True)

            except asyncio.TimeoutError:
                logger.error(
                    f"[TURN_FAILED] session_id={self.session.session_id} turn_id={item_turn_id} stage=TTS reason=timeout error='TTS synthesis exceeded 12s deadline'",
                    extra={"session_id": self.session.session_id}
                )
                self.session.mark_playback_finished(force=True)

            except Exception as e:
                logger.error(
                    f"[TURN_FAILED] session_id={self.session.session_id} turn_id={item_turn_id} stage=TTS reason=tts_failure error='{e}'",
                    extra={"session_id": self.session.session_id}
                )
                self.session.mark_playback_finished(force=True)

            finally:
                self.session.is_synthesizing = False
                delivery.reset(pace_token)
                now_ms = time.time() * 1000
                est_end = float(self.session.playback_estimated_end_time_ms or 0.0)
                if (token and token.is_cancelled) or self.session.is_generation_cancelled(item_gen_id) or (est_end <= now_ms + 50.0):
                    self.session.mark_playback_finished(force=True)
                else:
                    self.session.mark_playback_finished(force=False)

    async def handle_handoff_acknowledged(self, status: str = "resolving_target", hold_media: bool = True):
        """Called when Gateway emits handoff.acknowledged."""
        logger.info(f"[HANDOFF_ACKNOWLEDGED] Session {self.session.session_id} status={status}, hold_media={hold_media}", extra={"session_id": self.session.session_id})
        self.session.record_handoff_acknowledged(hold_media=hold_media)
        self._cancel_active_llm_task("Handoff acknowledged by gateway")

    async def handle_handoff_fallback(self, reason: str = "NO_ELIGIBLE_STAFF", prompt_instruction: Optional[str] = None):
        """
        Called when Gateway emits handoff.fallback.
        Exits transfer-waiting state, restores normal LLM/VAD turn-taking, speaks polite fallback response, and resumes conversation.
        """
        logger.info(f"[HANDOFF_FALLBACK] Session {self.session.session_id} reason={reason}, prompt_instruction={prompt_instruction}", extra={"session_id": self.session.session_id})
        self.session.record_handoff_fallback()

        active_lang = self.session.preferred_language or self.session.language or "en-IN"
        clean_text = (prompt_instruction or "").strip()
        # Filter out internal/system meta-instructions from being spoken verbatim by TTS
        if clean_text and any(clean_text.lower().startswith(prefix) for prefix in ("inform the caller", "tell the caller", "say to the caller", "instruct the caller")):
            clean_text = ""
        fallback_text = clean_text or MultilingualHandoffDetector.get_fallback_announcement(reason=reason, lang=active_lang)

        turn = self.session.start_new_turn(reason=f"Handoff fallback recovery: {reason}")
        turn.generated_text = fallback_text
        turn.state = TurnStateEnum.PROCESSING
        self.session.last_response_text = fallback_text
        self.session.append_message(role="assistant", content=fallback_text)

        self._emit_event(SessionEvent(
            event=EventType.RESPONSE_START,
            session_id=self.session.session_id,
            turn_id=turn.turn_id,
            generation_id=turn.generation_id
        ))
        self._emit_event(SessionEvent(
            event=EventType.RESPONSE_TEXT_DELTA,
            session_id=self.session.session_id,
            turn_id=turn.turn_id,
            generation_id=turn.generation_id,
            data={"delta": fallback_text}
        ))

        await self.queues.tts_in_queue.put({
            "delta": fallback_text,
            "turn_id": turn.turn_id,
            "generation_id": turn.generation_id,
            "token": turn.cancellation_token,
            "source": "handoff_fallback",
            "is_handoff": True,
            "is_system": True,
        })
        await self.queues.tts_in_queue.put({
            "delta": "__EOF__",
            "turn_id": turn.turn_id,
            "generation_id": turn.generation_id,
            "token": turn.cancellation_token,
            "source": "handoff_fallback",
            "is_handoff": True,
            "is_system": True,
        })
        self.session.reset_handoff_to_idle()
        self.session.conversation_state = "LISTENING"


