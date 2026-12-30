"""'Please call my father': ask for his number, wait for all digits, read it back, then ask the time (call of 22 Dec 2026)."""
import pytest

from app.brain.customers import CustomerRules
from app.brain.refiner import ReplyRefiner
from app.conversation.manager import CALLER_ID_DIRECTIVE
from app.pipeline.structured_input import DigitNormalizer, StructuredInputDetector as D


@pytest.mark.parametrize("reply,caller,want", [
    ("సరే అండి, మీ నాన్నగారి నంబర్ చెప్పండి.", "", True),
    ("తప్పకుండా అండి, మీ నాన్నగారి నెంబర్ చెప్తే మా కౌన్సిలర్ దానికి కాల్ చేసి మాట్లాడతారు.", "", True),
    ("Sure, please tell me your father's ten-digit number.", "", True),
    ("जी, अपने पिताजी का नंबर बताइए।", "", True),
    ("సరే అండి, నంబర్ చెప్పండి.", "నేను నెంబర్ చెప్తా, ఆ నెంబర్ కి కాల్ చేస్తారా?", True),
    ("సరే అండి, నంబర్ చెప్పండి.", "ఫీజు ఎంత?", False),
    ("మా కౌన్సిలర్ ఇదే నంబర్‌కి మీకు కాల్ చేస్తారు.", "కాల్ చేయండి", False),
    ("మీ నాన్నగారి నంబర్ 9876543210, కరెక్టేనా చెప్పండి?", "9876543210", False),
    ("దయచేసి మీ పేరు, ఫోన్ నంబర్ మరియు మీకు ఏ టైమింగ్స్ కావాలో చెప్తే నేను నమోదు చేసుకుంటాను.", "admission కావాలి", False),
    ("Your father can visit us, please tell me which day.", "", False),
])
def test_when_to_wait_for_digits(reply, caller, want):
    assert D.asks_for_other_number(reply, caller) is want


@pytest.mark.parametrize("text", ["నైన్ ఎయిట్ సెవెన్ సిక్స్ ఫైవ్ ఫోర్ త్రీ టూ వన్ జీరో", "नाइन एट सेवन सिक्स फाइव फोर थ्री टू वन जीरो", "98765 43210"])
def test_digits_in_any_script(text):
    assert DigitNormalizer.extract_digits(text) == "9876543210"


def kept(question, previous, lead="సరే అండి. "):
    r = ReplyRefiner(grounding="x", language="te-IN", rules=CustomerRules(enabled=True))
    r.no_question, r.previous_reply = previous.rstrip().endswith("?"), previous
    return question in r.feed(lead + question + " ") + r.flush()


OFFER = "మా కౌన్సిలర్ మీ పేరెంట్స్‌కి కాల్ చేయమంటారా?"
ASK, BACK, TIME = "మీ నాన్నగారి నంబర్ చెప్తారా?", "9876543210, కరెక్టేనా అండి?", "ఏ టైమ్ అయితే బాగుంటుంది?"


def test_steps_are_not_cut():
    assert kept(ASK, OFFER) and kept(BACK, ASK) and kept(TIME, BACK) and kept(TIME, OFFER)
    assert kept("వాళ్ళతో మాట్లాడటానికి ఏ టైమ్ అయితే బాగుంటుందో చెప్తారా అండి?", OFFER)   # cut on the real call


def test_no_nagging():
    assert not kept(ASK, "మీ నాన్నగారి నంబర్ చెప్తారా?")
    assert not kept(TIME, "ఏ టైమ్‌కి కాల్ చేయమంటారు?")
    assert not kept("When would you like to join the course?", "Which course do you want?")
    assert not kept("మీరు ఏ field లో పని చేస్తున్నారు?", OFFER)


def test_rule_text():
    assert "ANOTHER PERSON" in CALLER_ID_DIRECTIVE and "NEVER ask the caller for their phone" in CALLER_ID_DIRECTIVE


def reply(text, previous):
    r = ReplyRefiner(grounding="x", language="en-IN", rules=CustomerRules(enabled=True))
    r.no_question, r.previous_reply = True, previous
    return (r.feed(text) + r.flush()).strip()


def test_confirm_question_in_its_own_sentence_is_kept():
    t = "Got it, I noted 9876543211. Is that correct?"
    assert reply(t, "I noted 9876543210, is that correct?") == t
    assert "correct" not in reply("We have five courses. Is that correct?", "Which course?")


def test_a_question_already_being_spoken_is_finished():
    t = "Sure, I understand that you are at work now and cannot talk, so is morning or evening better?"
    assert reply(t, "Which course?") == t
