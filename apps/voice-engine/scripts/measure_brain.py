"""Measure what the response brain costs in time, on the real AI with an agent's real instructions.

For each question (alternating off/on, several rounds):
- AI first-token time with and without the 3 skills in the instructions;
- when the voice would start (ElevenLabs first-chunk rule) on the raw reply vs on the checked reply.
Usage: python measure_brain.py /path/to/system_prompt.txt [rounds]
"""
import asyncio
import statistics
import sys
import time

sys.path.insert(0, ".")
from app.brain.customers import CustomerRules  # noqa: E402
from app.brain.refiner import ReplyRefiner  # noqa: E402
from app.brain.skills import skills_block  # noqa: E402
from app.conversation.prompts import PLATFORM_VOICE_RULES  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.llm.sarvam import SarvamLLMProvider  # noqa: E402
from app.tts.text_normalizer import SpeechTextNormalizer  # noqa: E402

QUESTIONS = [
    ("te-IN", "కోర్సుల ఫీజు ఎంత అండి?"),
    ("te-IN", "కోర్సు అయిపోయాక జాబ్ గ్యారంటీ ఇస్తారా?"),
    ("te-IN", "ఏదైనా డిస్కౌంట్ ఉందా?"),
    ("en-IN", "Is placement 100 percent guaranteed after the course?"),
    ("en-IN", "The fee is too high for me, why should I join?"),
    ("hi-IN", "कोर्स की फीस कितनी है?"),
]


def voice_start(events, lang):
    """events: list of (t, text) as handed to the voice; return time the voice would get its first chunk."""
    buf = ""
    for t, d in events:
        buf += d
        seg, _ = SpeechTextNormalizer.extract_safe_chunk(buf, min_chars=35, max_chars=250, is_eof=False,
                                                         is_first_chunk=True, language_code=lang)
        if seg:
            return t
    return events[-1][0] if events else None


async def one(llm, system, lang, q, with_checker):
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": q}]
    t0 = time.perf_counter()
    raw, out, first = [], [], None
    brain = ReplyRefiner.from_messages(msgs, lang, CustomerRules(enabled=True)) if with_checker else None
    async for ch in llm.stream_chat(msgs):
        now = time.perf_counter() - t0
        if ch.delta:
            if first is None and ch.delta.strip():
                first = now
            raw.append((now, ch.delta))
            say = brain.feed(ch.delta) if brain else ch.delta
            if say:
                out.append((now, say))
    if brain:
        rest = brain.flush()
        if rest:
            out.append((time.perf_counter() - t0, rest))
    text = "".join(d for _, d in out)
    return first, voice_start(raw, lang), voice_start(out, lang), text, (brain.findings if brain else [])


async def main():
    prompt = open(sys.argv[1], encoding="utf-8").read()
    rounds = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    s = get_settings()
    llm = SarvamLLMProvider(api_key=s.sarvam_api_key, model=s.llm_model)
    base = prompt + PLATFORM_VOICE_RULES
    with_skills = base + "\n\n" + skills_block() + "\n"
    res = {"off": [], "on": []}
    print(f"instructions: {len(base)} chars; with skills: {len(with_skills)} chars (+{len(with_skills) - len(base)})")
    for r in range(rounds):
        for lang, q in QUESTIONS:
            for mode in (("off", "on") if r % 2 == 0 else ("on", "off")):
                sysmsg = with_skills if mode == "on" else base
                try:
                    first, vs_raw, vs_out, text, f = await one(llm, sysmsg, lang, q, mode == "on")
                except Exception as e:  # network hiccup: skip this sample
                    print("skip", e)
                    continue
                res[mode].append((first, vs_raw, vs_out))
                if r == 0:
                    tag = f" REPLACED{[x.kind for x in f]}" if f else ""
                    print(f"[{mode}] {lang} Q: {q}\n      A: {text.strip()[:230]}{tag}")
    med = lambda xs: statistics.median([x for x in xs if x is not None])  # noqa: E731
    for mode in ("off", "on"):
        rows = res[mode]
        print(f"{mode}: n={len(rows)} first_token_ms={med([a for a, _, _ in rows]) * 1000:.0f} "
              f"voice_start_raw_ms={med([b for _, b, _ in rows]) * 1000:.0f} "
              f"voice_start_checked_ms={med([c for _, _, c in rows]) * 1000:.0f}")
    gap = [c - b for _, b, c in res["on"] if b is not None and c is not None]
    print(f"checker hold before voice (same stream): median {statistics.median(gap) * 1000:.1f} ms, max {max(gap) * 1000:.1f} ms")


asyncio.run(main())
