"""Check the trial's voice-specific cache. Use --generate to synthesize missing clips before rollout."""
import json,sys,asyncio,os
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.api.websocket import _apply_agent_voice
from app.core.config import get_settings
from app.compliance.notice import has_disclosure_and_notice
from app.pipeline.engine import _greeting_disk_save,_greeting_disk_load
from app.session.state import SessionState
async def main():
 profiles=json.loads(Path(__file__).with_name("trial_voices.json").read_text(encoding="utf-8"))
 write="--generate" in sys.argv
 for p in profiles:
  prons=p["pronunciations"]
  lang=p['lang']
  s=SessionState(session_id='trial-preview',organization_id='trial',agent_id='trial',language=lang,primary_language=lang,agent_voice=p['voice'],agent_name=p['name'],institution_name=p['brand'],business_name=p['brand'],greeting_message=p['hello'],speech_config={'primary_language':lang,'custom_settings':{'welcome_messages':{lang:p['hello']}}})
  settings=get_settings()
  t=_apply_agent_voice(s,settings,None)
  t.pronunciation_overrides=prons
  text=s.get_greeting_text()
  if text != p["hello"] or not has_disclosure_and_notice(text): raise ValueError("Invalid disclosure")
  speaker=t.resolve_speaker(lang)
  if speaker != p["speaker"]: raise ValueError("Voice mismatch")
  key=f'{text}:{speaker}:{lang}'
  pcm=_greeting_disk_load(key,t)
  if not pcm and write:
   pcm=await t.synthesize_text(text,language_code=lang,speaker=speaker,use_cache=False)
   if not 32000<len(pcm)<480000: raise ValueError("Unexpected PCM length")
   _greeting_disk_save(key,t,pcm)
   if _greeting_disk_load(key,t)!=pcm: raise IOError("Cache write failed")
  print(p['name'],lang,speaker,'audio seconds',len(pcm or b'')/32000)
  await t.close()
if __name__ == "__main__":
 asyncio.run(main())
