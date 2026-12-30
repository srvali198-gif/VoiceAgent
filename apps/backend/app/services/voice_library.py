"""Agent voice resolution without exposing provider credentials to the dashboard."""
import re
from app.services.voice_catalog import clean_persona_name
import httpx
from app.core.config import settings
from app.core.exceptions import AppException
from app.services.voice_catalog import is_valid_voice_id, merge_voice_adjustments, voice_persona


async def premium(body=None):
    url = settings.VOICE_ENGINE_URL.rstrip("/") + "/internal/voice-library"
    try:
        async with httpx.AsyncClient(timeout=22 if body else 9, headers={
            "X-Internal-Service-Key":settings.INTERNAL_SERVICE_KEY}) as client:
            result = await client.post(url+"/preview",json=body) if body else await client.get(url)
            if result.status_code == 422:
                raise AppException("This speaker does not support that language.",status_code=422)
            return result.raise_for_status().json()
    except (httpx.HTTPError,ValueError):
        raise AppException("Premium voices are unavailable. Retry or select a standard voice.",status_code=503) from None


async def choose_voice(voice_id, language, pace, previous, premium_allowed):
    if voice_id.startswith("elevenlabs:"):
        if not premium_allowed:
            raise AppException("Premium calling plan required. No changes saved.",status_code=403)
        item=next((v for v in await premium() if v["id"]==voice_id),None)
        if not item or language not in item["supported_languages"]:
            raise AppException("Premium speaker or language unavailable.",status_code=422)
        name = clean_persona_name(item["name"].split(" - ")[0])
        if not name:
            raise AppException("Invalid voice name.", status_code=422)
        return dict(provider="elevenlabs",voice_id=voice_id.split(":",1)[1],persona_name=name,
                    persona_gender=item["gender"].lower())
    if not is_valid_voice_id(voice_id):
        raise AppException("Choose a voice from the voice library.",status_code=422)
    return dict(provider="sarvam",speaker=voice_id,pace=float(pace),
                **voice_persona(voice_id),**merge_voice_adjustments(previous))


# Keep the administrative label and business references intact.
_TELUGU = dict(zip(
    "Sana Ria Riya Bhoomi Ishita Neha Pooja Ritu Priya Kavitha Simran Shubh Aditya Kavya Roopa Shreya Rahul Rohan Dev Amit Ashutosh Ratan Varun Manan Sumit Kabir Aayan Advait Anand Tanya Tarun Sunny Mani Gokul Vijay Shruti Suhani Mohit Rehan Soham Rupali".split(),
    "సనా రియా రియా భూమి ఇషిత నేహా పూజ రితు ప్రియా కవిత సిమ్రన్ శుభ్ ఆదిత్య కావ్య రూప శ్రేయ రాహుల్ రోహన్ దేవ్ అమిత్ అశుతోష్ రతన్ వరుణ్ మనన్ సుమిత్ కబీర్ ఆయాన్ అద్వైత్ ఆనంద్ తాన్య తరుణ్ సన్నీ మణి గోకుల్ విజయ్ శ్రుతి సుహాని మోహిత్ రెహాన్ సోహమ్ రూపాలి".split(),
))


def sync_identity(label, config, updates, custom, selected):
    """Update only self introductions, including language-specific greeting overrides."""
    name = selected["persona_name"]
    previous = (config.custom_settings or {}).get("agent_voice") or {}
    names = {label.split(" - ")[0].strip(), previous.get("persona_name"), previous.get("speaker")}
    aliases = {v.strip() for v in names if isinstance(v, str) and v.strip()}
    aliases.update(_TELUGU.get(v.title(), v) for v in list(aliases))
    alternatives = "|".join(re.escape(v) for v in sorted(aliases, key=len, reverse=True))
    intro = re.compile(
        r"(?<!\w)(I am|I['’]m|my name is|this is|you are|your name is|introduce yourself as|నేను|నా పేరు|मैं|मेरा नाम)"
        r"(\s+)(?:" + alternatives + r")(?=$|[\s,.!?;:।'’\"-])", re.I)

    def render(text):
        if not isinstance(text, str) or not aliases:
            return text
        def replace(match):
            spoken = _TELUGU.get(name, name) if match[1] in ("నేను", "నా పేరు") else name
            return match[1] + match[2] + spoken
        return intro.sub(replace, text)

    for field in ("welcome_message", "system_prompt"):
        text = updates.get(field, getattr(config, field))
        updated = render(text)
        if updated != text:
            updates[field] = updated
    variants = custom.get("welcome_messages")
    if isinstance(variants, dict):
        custom["welcome_messages"] = {code: render(value) for code, value in variants.items()}
