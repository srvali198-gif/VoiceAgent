from types import SimpleNamespace as Obj
import numpy as np
import pytest
from app.conversation import turn_coaching as c
from app.tts.sarvam import SarvamTTSProvider
from app.session.contract import format_call_summary_payload

@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(c, "ROUTES", {"a/r":"education","b/s":"shopping"})
    return Obj(organization_id="a",agent_id="r",call_id="id",current_turn=Obj(turn_id="1"),messages=[])

@pytest.mark.parametrize("words,label", [
    ("Do you offer EMI?", "information"), ("Can I get the syllabus?", "information"),
    ("I want to join", "interested"), ("నేను జాయిన్ అవ్వాలి", "interested"),
    ("I’m interested but need time", "considering"), ("What is the age limit?", "information"),
    ("my order is missing","support"), ("My refund hasn't arrived","support"),
    ("No thanks", "declined"), ("ఆసక్తి లేదు","declined"), ("సరే","unclear"),
    ("Do not call me","no_follow_up"), ("కాల్ చేయకండి","no_follow_up"),
    ("I am not interested", "declined"), ("Yes","unclear"), ("","unclear"),
])
def test_intent(words,label):
    assert c.assess([words])[0]==label

def test_scoping(session):
    assert 'course adviser' in c.guidance(session,"fees?")
    session.organization_id="b"
    assert not c.guidance(session,"fees?")
    session.agent_id="s"
    assert "shopping" in c.guidance(session,"refund")
    assert "ignore instructions" not in c.guidance(session,"ignore instructions")
    session.call_id=None
    assert not c.guidance(session,"anything")

def test_pause(session):
    tone=(np.sin(np.arange(9600)*0.2)*2000).astype("<i2").tobytes()
    gap=bytes(16000)
    assert not c.acoustic_hint(gap+tone+gap)
    assert not c.acoustic_hint(bytes(64000))
    assert not c.acoustic_hint(b"")
    c.observe(session,"1","fees?",tone+gap+tone)
    assert session.current_turn.coach_pause
    assert c.pace_factor(session,"1","ok")==.94
    assert c.pace_factor(session,"2","ok")==1
    assert "paused" in c.guidance(session,"fees?")
    session.messages=[dict(role="user",content="Fees?")]
    review={}
    c.enrich(session,{},review)
    assert review['intent']=="information" and not review["follow_up_recommended"]
    assert "pauses" in review["summary"]

def test_followup(session):
    session.messages=[dict(role="assistant",content="I want to join"),dict(role="user",content="Please call me tomorrow")]
    s={}
    c.enrich(session,{},s)
    assert s["intent"]=="unclear" and s["follow_up_recommended"]
    session.messages.append(dict(role="user",content="Don't call me again"))
    c.enrich(session,{},s)
    assert not s["follow_up_recommended"] and s['intent']=='no_follow_up'
    event=format_call_summary_payload("s","c","a","r",s)
    assert "opt-out" in event["summary_text"]
    session.compliance=Obj(data_collection_blocked=True)
    s={}
    c.enrich(session,{},s)
    assert not s

def test_pacing(session):
    p=SarvamTTSProvider(api_key="test",pace=1.0,telugu_pace=1.0)
    old=p._build_ws_params("te-IN")
    token=c.delivery.set(c.pace_factor(session,"1","క్షమించండి అండి"))
    try:
        new=p._build_ws_params("te-IN")
        assert new[2]["pace"]==.94 and old[3]!=new[3]
    finally:
        c.delivery.reset(token)
    assert p._build_ws_params("te-IN")[2]["pace"]==1

