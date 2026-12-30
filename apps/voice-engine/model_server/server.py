"""STT and TTS model server for the voice engine. Run on the GPU host; bind to loopback.

POST /stt?sample_rate=16000&language=te-IN   body: PCM16 mono  -> {text, language_code, confidence}
POST /tts {"text","language","plan"}                           -> 16 kHz PCM16 mono stream

Settings (terminal variables, else apps/backend/.env):
  STT_MODEL_PATH       default large-v3-turbo (name or local folder)
  STT_DEVICE / STT_COMPUTE_TYPE   default cuda / int8_float16
  PARLER_MODEL_PATH    default ai4bharat/indic-parler-tts (gated: needs HF_TOKEN)
  KOKORO_MODEL_PATH    optional local folder holding config.json and kokoro-v1_0.pth
  TTS_DEVICE           default cuda
  KOKORO_PLANS         plans whose English/Hindi use Kokoro, default "premium"
  ENABLE_STT / ENABLE_PARLER / ENABLE_KOKORO   default true (to split across GPUs or save memory)
"""
import importlib.util
import os
import re
import threading
from contextlib import asynccontextmanager
from math import gcd
from pathlib import Path

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from scipy.signal import resample_poly

# Only this server's own settings are read from the shared file, never the credentials in it.
ENV_PREFIXES = ("STT_", "TTS_DEVICE", "PARLER_", "KOKORO_", "ENABLE_STT", "ENABLE_PARLER", "ENABLE_KOKORO", "HF_")


def load_shared_env(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        key = key.strip()
        if sep and key.startswith(ENV_PREFIXES):
            os.environ.setdefault(key, value.strip().strip("\"'"))


for parent in Path(__file__).resolve().parents:
    if parent.name == "apps":
        load_shared_env(parent / "backend" / ".env")

# Windows: faster-whisper needs the CUDA libraries that ship inside torch.
_torch = importlib.util.find_spec("torch") if os.name == "nt" else None
if _torch and _torch.origin:
    os.environ["PATH"] = str(Path(_torch.origin).parent / "lib") + os.pathsep + os.environ.get("PATH", "")

LANGS = {"en": "en-IN", "hi": "hi-IN", "te": "te-IN"}
MODELS: dict = {}
LOCKS = {name: threading.Lock() for name in ("stt", "parler", "kokoro")}

# Speaker descriptions Parler is conditioned on (voice names from the model card).
PARLER_VOICES = {
    "en": os.getenv("PARLER_VOICE_EN", "Mary speaks"),
    "hi": os.getenv("PARLER_VOICE_HI", "Divya speaks"),
    "te": os.getenv("PARLER_VOICE_TE", "Lalitha speaks"),
}
PARLER_STYLE = " at a moderate pace in a clear, warm voice. The recording is very high quality with no background noise."
KOKORO_VOICES = {"en": os.getenv("KOKORO_VOICE_EN", "af_heart"), "hi": os.getenv("KOKORO_VOICE_HI", "hf_alpha")}


def enabled(name: str) -> bool:
    return os.getenv(f"ENABLE_{name}", "true").lower() == "true"


def load_models() -> None:
    if enabled("STT"):
        from faster_whisper import WhisperModel
        MODELS["stt"] = WhisperModel(os.getenv("STT_MODEL_PATH", "large-v3-turbo"),
                                     device=os.getenv("STT_DEVICE", "cuda"),
                                     compute_type=os.getenv("STT_COMPUTE_TYPE", "int8_float16"))
    device = os.getenv("TTS_DEVICE", "cuda")
    if enabled("KOKORO"):
        from kokoro import KModel, KPipeline
        folder = os.getenv("KOKORO_MODEL_PATH")
        files = {"config": os.path.join(folder, "config.json"),
                 "model": os.path.join(folder, "kokoro-v1_0.pth")} if folder else {}
        model = KModel(repo_id="hexgrad/Kokoro-82M", **files).to(device).eval()
        MODELS["kokoro"] = {lang: KPipeline(lang_code=code, repo_id="hexgrad/Kokoro-82M", model=model)
                            for lang, code in (("en", "a"), ("hi", "h"))}
    if enabled("PARLER"):
        import torch
        from parler_tts import ParlerTTSForConditionalGeneration
        from transformers import AutoTokenizer
        path = os.getenv("PARLER_MODEL_PATH", "ai4bharat/indic-parler-tts")
        dtype = torch.float16 if device.startswith("cuda") else torch.float32
        model = ParlerTTSForConditionalGeneration.from_pretrained(path, torch_dtype=dtype).to(device).eval()
        MODELS["parler"] = (model, AutoTokenizer.from_pretrained(path),
                            AutoTokenizer.from_pretrained(model.config.text_encoder._name_or_path), device)


@asynccontextmanager
async def lifespan(_app):
    load_models()
    if "kokoro" in MODELS:
        warm_up()
    yield
    MODELS.clear()


app = FastAPI(title="Callwise model server", lifespan=lifespan)


def to_pcm16k(audio: np.ndarray, rate: int) -> bytes:
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    if rate != 16000:
        step = gcd(16000, rate)
        audio = resample_poly(audio, 16000 // step, rate // step)
    return (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16).tobytes()


@app.get("/health")
def health():
    return {"status": "ok", "models": sorted(MODELS)}


def transcribe(audio: np.ndarray, language: str | None, hotwords: str | None) -> dict:
    model = MODELS["stt"]
    with LOCKS["stt"]:
        probability = 1.0
        if language is None:
            # Restrict auto-detection to the supported languages.
            _, _, all_probs = model.detect_language(audio)
            probs = dict(all_probs)
            language = max(LANGS, key=lambda code: probs.get(code, 0.0))
            probability = probs.get(language, 0.0)
        segments, _ = model.transcribe(audio, language=language, task="transcribe", beam_size=1,
                                       temperature=0.0, condition_on_previous_text=False,
                                       without_timestamps=True, hotwords=hotwords)
        # Drop segments Whisper itself marks as probably silence (it otherwise invents text).
        text = " ".join(s.text.strip() for s in segments
                        if not (s.no_speech_prob > 0.6 and s.avg_logprob < -1.0))
    return {"text": text.strip(), "language_code": LANGS[language], "confidence": round(float(probability), 3)}


@app.post("/stt")
async def stt(request: Request, sample_rate: int = 16000, language: str | None = None, hotwords: str | None = None):
    if "stt" not in MODELS:
        raise HTTPException(503, "STT model not loaded")
    raw = await request.body()
    if not 8000 <= sample_rate <= 48000 or len(raw) > sample_rate * 2 * 60:
        raise HTTPException(413, "Unsupported sample rate or audio longer than 60 s")
    audio = np.frombuffer(raw[: len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
    if sample_rate != 16000:
        step = gcd(16000, sample_rate)
        audio = resample_poly(audio, 16000 // step, sample_rate // step).astype(np.float32)
    code = language.split("-")[0].lower() if language else None
    if code is not None and code not in LANGS:
        raise HTTPException(422, "Language must be en, hi or te")
    return await run_in_threadpool(transcribe, audio, code, hotwords)


class Speech(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    language: str = "en-IN"
    plan: str = "standard"
    trim_start: bool = False  # set for the first phrase of a reply


def trim_leading_silence(pcm: bytes, keep_ms: int = 30) -> bytes:
    """Kokoro starts with about 0.35 s of silence; keep only a short lead-in."""
    loud = np.flatnonzero(np.abs(np.frombuffer(pcm, dtype=np.int16).astype(np.int32)) > 300)
    if not loud.size:
        return pcm
    return pcm[max(0, int(loud[0]) - keep_ms * 16) * 2:]


def kokoro_audio(text: str, lang: str, trim: bool = False):
    results = MODELS["kokoro"][lang](text, voice=KOKORO_VOICES[lang])
    while True:
        # Hold the lock only while synthesizing, so a slow or cancelled client cannot block others.
        with LOCKS["kokoro"]:
            item = next(results, None)
            if item is None:
                return
            pcm = to_pcm16k(item.audio.cpu().numpy(), 24000)
        if trim:
            pcm, trim = trim_leading_silence(pcm), False
        yield pcm


def warm_up() -> None:
    """The first synthesis per language is slow (voice and phonemizer load); pay that at startup."""
    for lang, text in (("en", "Hello."), ("hi", "नमस्ते।")):
        for _ in kokoro_audio(text, lang):
            pass


def parler_audio(text: str, lang: str):
    import torch
    model, tokenizer, description_tokenizer, device = MODELS["parler"]
    description = description_tokenizer(PARLER_VOICES[lang] + PARLER_STYLE, return_tensors="pt").to(device)
    # Short sentences keep the delay before first audio low.
    for part in filter(None, (p.strip() for p in re.split(r"(?<=[.?!।,;])\s+", text))):
        prompt = tokenizer(part, return_tensors="pt").to(device)
        with LOCKS["parler"], torch.inference_mode():
            audio = model.generate(input_ids=description.input_ids, attention_mask=description.attention_mask,
                                   prompt_input_ids=prompt.input_ids,
                                   prompt_attention_mask=prompt.attention_mask)
        yield to_pcm16k(audio.float().cpu().numpy(), model.config.sampling_rate)


def choose_model(lang: str, plan: str) -> str:
    plans = os.getenv("KOKORO_PLANS", "premium").split(",")
    if lang in KOKORO_VOICES and "kokoro" in MODELS and (plan in plans or "parler" not in MODELS):
        return "kokoro"
    if "parler" in MODELS:
        return "parler"
    raise HTTPException(503, f"No loaded model can speak '{lang}'")


@app.post("/tts")
def tts(body: Speech):
    lang = body.language.split("-")[0].lower()
    if lang not in LANGS:
        raise HTTPException(422, "Language must be en, hi or te")
    if choose_model(lang, body.plan) == "kokoro":
        audio = kokoro_audio(body.text, lang, trim=body.trim_start)
    else:
        audio = parler_audio(body.text, lang)
    return StreamingResponse(audio, media_type="application/octet-stream")
