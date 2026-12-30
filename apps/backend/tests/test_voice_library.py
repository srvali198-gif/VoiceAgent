import asyncio
import pytest
from app.services import voice_library as lib
from app.core.exceptions import AppException


def choose(id,lang="te-IN",plan=False):
    return asyncio.run(lib.choose_voice(id,lang,0.96,{"speaker":"kavitha"},plan))


def test_voice_identity_and_sync():
    result=choose("pooja")
    assert result["persona_name"]=="Pooja"
    assert result["provider"]=="sarvam" and result["speaker"]=="pooja"
    assert result["pace"]==0.96


@pytest.mark.parametrize("voice",["unknownspeaker","elevenlabs:UnknownID"])
def test_block_unavailable(voice):
    with pytest.raises(AppException):
        choose(voice)


def test_premium_language_and_case(monkeypatch):
    vid="elevenlabs:CaseSensitive"
    async def catalog():
        return [{"id":vid,"name":"Alice - Bright","gender":"Female","supported_languages":["en-IN"]}]
    monkeypatch.setattr(lib,"premium",catalog)
    with pytest.raises(AppException):choose(vid,plan=True)
    with pytest.raises(AppException):choose(vid.lower(),"en-IN",True)
    assert choose(vid,"en-IN",True)["voice_id"]=="CaseSensitive"


def test_repeat_switches():
    from types import SimpleNamespace
    custom = {"agent_voice":{"persona_name":"Sana"}, "welcome_messages":{"te-IN":"నేను సనా, క్విక్ కార్ట్."}}
    cfg = SimpleNamespace(custom_settings=custom, welcome_message="Hi, I'm Sana.", system_prompt="You are Sana. Keep Sana Services.")
    for voice, spoken in [("neha","నేహా"),("pooja","పూజ"),("simran","సిమ్రన్")]:
        selected=choose(voice)
        updates={}
        lib.sync_identity("Sana",cfg,updates,custom,selected)
        custom["agent_voice"]=selected
        vars(cfg).update(updates)
        assert cfg.welcome_message=="Hi, I'm "+voice.title()+"."
        assert cfg.system_prompt=="You are "+voice.title()+". Keep Sana Services."
        assert custom["welcome_messages"]["te-IN"]=="నేను "+spoken+", క్విక్ కార్ట్."
