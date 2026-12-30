def test_soft_phone_profile(monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    from app.conversation import turn_coaching
    from app.api.websocket import _apply_agent_voice, get_settings
    monkeypatch.setattr(turn_coaching, 'ROUTES', {'x/y':'education'})
    sess=SimpleNamespace(call_id='demo',organization_id='x',agent_id='y',agent_voice={'provider':'sarvam','speaker':'dev','pace':1.0,'pitch':0})
    cfg=get_settings().model_copy(update={'sarvam_api_key':'test'})
    t=_apply_agent_voice(sess,cfg,None)
    assert t.voice_params['pitch']==-0.12 and t.pace==0.95
    assert t._leveler._eq_sos is None
    pcm=(14000*np.sin(np.arange(16000)*0.1)).astype(np.int16).tobytes()
    out=np.frombuffer(t._leveler.process(pcm),dtype=np.int16).astype(float)
    assert -22.1 < 20*np.log10(np.sqrt(np.mean(out**2))/32768) < -21.9
    sess.organization_id='other'
    other=_apply_agent_voice(sess,cfg,None)
    assert not getattr(other,'soft_delivery',False) and other.pace==1.0 and t.cache_tag!=other.cache_tag



def test_soft_prewarm_only_connects(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock
    from app.tts.sarvam import SarvamTTSProvider
    from app.tts.cache import TTSCacheManager
    t = SarvamTTSProvider(api_key="test", model="bulbul:v3", default_speaker="dev")
    t.cache_tag = "@pace0.97"
    t.use_soft_delivery()
    client = AsyncMock()
    monkeypatch.setattr(t, "_get_client", lambda: client)
    monkeypatch.setattr(TTSCacheManager, "load_warm_list", lambda: [{"text":"Hello","lang":"en-IN","speaker":"dev:@pace0.97"}])
    synth = AsyncMock()
    monkeypatch.setattr(t, "synthesize_text", synth)
    assert asyncio.run(t.prewarm())
    client.request.assert_awaited_once()
    synth.assert_not_awaited()
