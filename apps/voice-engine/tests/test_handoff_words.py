"""Callers asking for the call centre / customer care / team are transferred; ordinary questions are not."""
import pytest

from app.conversation.handoff_detector import MultilingualHandoffDetector as D


@pytest.mark.parametrize("text", [
    "నాకు కాల్ సెంటర్ తో మాట్లాడాలి.",
    "customer care కి కనెక్ట్ చేయండి",
    "మీ team తో మాట్లాడాలి",
    "నాకు counsellor తో మాట్లాడాలి",
    "I want to talk to the call center",
    "మీరు కాంటాక్ట్ మాట్లాడాలి.",
    "मुझे कस्टमर केयर से बात करनी है",
])
def test_person_requests_trigger(text):
    r = D.detect(text=text, lang="te-IN", out_of_scope_turns=0)
    assert r.is_handoff_requested and r.confidence >= 0.85, text


@pytest.mark.parametrize("text", [
    "మీ team నుంచి call వస్తుందా?",
    "నాకు SailPoint తో మాట్లాడాలి",
    "ఫీజు ఎంత?",
    "team work ఎలా ఉంటుంది?",
    "మీ contact number ఇవ్వండి",
])
def test_ordinary_lines_do_not_trigger(text):
    r = D.detect(text=text, lang="te-IN", out_of_scope_turns=0)
    assert not (r.is_handoff_requested and r.confidence >= 0.85), text



OFFER = "మా counsellor కి ఇప్పుడే connect చేయమంటారా అండి?"


@pytest.mark.parametrize("yes", ["అవును", "సరే అండి", "హా", "yes", "ok please", "కనెక్ట్ చేయండి", "हाँ जी"])
def test_yes_after_offer_connects(yes):
    r = D.detect(text=yes, lang="te-IN", last_agent_text=OFFER)
    assert r.is_handoff_requested and r.confidence >= 0.85, yes


@pytest.mark.parametrize("text,last", [
    ("అవును", "ఫీజు వివరాలు కావాలా అండి?"),                 # yes to a different question
    ("సరే", "మా counsellor మీకు కాల్ చేస్తారు."),           # no question asked
    ("అవును కానీ ముందు ఫీజు ఎంత?", OFFER),                 # not a plain yes
])
def test_yes_without_offer_does_not_connect(text, last):
    r = D.detect(text=text, lang="te-IN", last_agent_text=last)
    assert not (r.is_handoff_requested and r.confidence >= 0.85), text
