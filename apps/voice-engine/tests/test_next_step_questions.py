"""Two questions in a row are still dropped, except a next step the caller has not just been offered."""
import pytest

from app.brain.customers import CustomerRules
from app.brain.refiner import ReplyRefiner, _is_next_step

COURSE_Q = "సరే అండి, పర్వాలేదు. మరి మీకు ఏ కోర్సు గురించి తెలుసుకోవాలని ఉంది?"
CALL_Q = "It is good to decide together. Shall our counsellor call you and your parents?"


def say(question, previous, lead="మంచిదే అండి, ఇంట్లో అందరూ కలిసి నిర్ణయం తీసుకోవడం. "):
    r = ReplyRefiner(grounding="x", language="te-IN", rules=CustomerRules(enabled=True))
    r.no_question, r.previous_reply = previous.rstrip().endswith("?"), previous
    return question in r.feed(lead + question + " ") + r.flush()


# Real lines from calls, 15-22 December
KEEP = [
    "మీరు నిర్ణయం తీసుకునేలోపు మా కౌన్సిలర్ మీకు కాల్ చేస్తే బాగుంటుందా, లేక ఇప్పుడు ఏమైనా doubts ఉన్నాయా?",
    "మీ పేరెంట్స్‌తో కలిసి మా కౌన్సిలర్ మాట్లాడేలా కాల్ పెట్టమంటారా, లేక వివరాలు ఇప్పుడు చెప్పమంటారా అండి?",
    "మరి ఈ రోజు రాత్రి 9 గంటల తర్వాత ఏ సమయంలో కాల్ చేయమంటారు?",
    "మరి ఇదే నంబర్‌కి కాల్ చేయమంటారా, లేక ముందు details WhatsApp లో పంపమంటారా అండి?",
    "ఇప్పుడు మాట్లాడతారా అండి, లేక తర్వాత call చేయమంటారా?",
    "Shall I set up a call with our counsellor and your parents?",
    "Would you like to visit our Ameerpet centre?",
    "What time should our team call you?",
    "क्या मैं हमारे counsellor से आपकी call करवा दूँ?",
    "क्या हमारी टीम आपको कॉल कर दे, आप कब बात करना चाहेंगे?",
    "हमारे counselor आपके parents के साथ इसी number पर बात कर लें, या मैं अभी details बता दूँ?",
]
DROP = [
    "మీరు ప్రస్తుతం ఏ field లో పని చేస్తున్నారు అండి?",
    "మా cybersecurity IAM ప్రోగ్రామ్ గురించి ఏమైనా తెలుసుకోవాలనుకుంటున్నారా అండి?",
    "వీటిలో దేని గురించి చెప్పమంటారు?",
    "మా cybersecurity IAM ప్రోగ్రామ్ లో ఐదు courses ఉన్నాయి, వాటి గురించి చెప్పమంటారా?",
    "మీకు ఆన్లైన్ బ్యాచ్ కావాలా, లేక అమీర్‌పేట్ సెంటర్ కి రావాలా అండి?",
    "మీకు ఫీజు వివరాలు కావాలా, లేక జాయినింగ్ ప్రాసెస్ గురించి చెప్పమంటారా?",
    "మీకు రిఫండ్ కాకుండా జాబ్ అసిస్టెన్స్ గురించి ఏమైనా తెలుసుకోవాలా అండి?",
    "వివరాలు ఇప్పుడు ఫోన్ లోనే చెప్పమంటారా?",
    "ఇంకేమైనా సహాయం కావాలా అండి?",
    "Which one would you like to know about?",
    "Shall I explain the fee on this call?",
    "When would you like to join the course?",
    "क्या मैं call पर ही fees बता दूँ?",
    "क्या आप अभी job कर रहे हैं?",
]


@pytest.mark.parametrize("q", KEEP)
def test_next_step_is_kept_after_another_question(q):
    assert say(q, COURSE_Q)


@pytest.mark.parametrize("q", DROP)
def test_general_question_is_still_dropped(q):
    assert not say(q, COURSE_Q)
    assert say(q, "ఫీజు రెండు లక్షలు అండి.")          # fine when the previous reply asked nothing


def test_same_offer_is_not_repeated_but_the_time_can_be_asked():
    assert not say("Shall I arrange a call back?", CALL_Q)
    assert say("What time should our counsellor call you?", CALL_Q)
    assert not say("When shall we call you?", "Sure. What time should our counsellor call you?")
    assert say("Shall I arrange a call back?", "Our counsellor can call you. Which course do you want?")


def test_kept_question_is_still_checked_for_promises():
    r = ReplyRefiner(grounding="x", language="en-IN", rules=CustomerRules(enabled=True))
    r.no_question, r.previous_reply = True, "Which course?"
    out = r.feed("I understand. Shall our counsellor call you about the guaranteed job? ") + r.flush()
    assert "guaranteed" not in out
