"""Response brain: guardrail checker, per-customer settings, skills, and that it adds no waiting."""
import json
import os
import time

import pytest

from app.brain.customers import CustomerRules, rules_for
from app.brain.guardrails import load_guardrails
from app.brain.refiner import ReplyRefiner, refine_text
from app.brain.skills import add_skills, skills_block

DATA = json.load(open(os.path.join(os.path.dirname(__file__), "brain_sample_turns.json"), encoding="utf-8"))
G = load_guardrails()


@pytest.mark.parametrize("turn", DATA["turns"], ids=[t["id"] for t in DATA["turns"]])
def test_sample_turns(turn):
    out, findings = refine_text(turn["reply"], DATA["grounding"], turn["lang"])
    confirm = G.confirm_line(turn["lang"])
    if turn["expect"] == "unchanged":
        assert out == turn["reply"], findings
        assert not findings
    else:
        assert findings and findings[0].kind == turn["kind"], findings
        assert out.count(confirm) == 1, out
    if turn["expect"] == "replaced_once":
        assert len(findings) == 2 and "discount" not in out.lower()
        assert out.rstrip().endswith("Shall I book a demo?")


def test_safe_parts_of_a_reply_are_kept():
    out, _ = refine_text("You will get a guaranteed job. Batches start on 5th January.", DATA["grounding"], "en-IN")
    assert out == G.confirm_line("en-IN") + " Batches start on 5th January."


@pytest.mark.parametrize("lang,reply", [
    ("te-IN", "నేను జాబ్ గ్యారంటీ ఇవ్వలేను అండి, కానీ మా ప్రోగ్రామ్‌లో జాబ్ అసిస్టెన్స్ ఉంటుంది."),
    ("te-IN", "ప్లేస్‌మెంట్ వంద శాతం గ్యారెంటీ అని నేను చెప్పలేను."),
    ("en-IN", "I cannot guarantee a job, but we do give placement assistance."),
    ("en-IN", "There is no discount right now."),
    ("hi-IN", "नौकरी की गारंटी हम नहीं दे सकते।"),
    ("te-IN", "డిస్కౌంట్ వివరాలు ప్రస్తుతం నా దగ్గర లేవు అండి, మా టీమ్ కన్ఫర్మ్ చేసి చెప్తారు."),
    ("en-IN", "About the scholarship, our team will confirm and call back."),
    ("te-IN", "మిగతా బ్యాలెన్స్ ఆఫర్ లెటర్ వచ్చాక కడతారు అండి."),
    ("hi-IN", "बाकी पैसे ऑफर लेटर आने के बाद देने होते हैं।"),
])
def test_correct_refusals_and_safe_words_are_kept(lang, reply):
    out, f = refine_text(reply, DATA["grounding"], lang)
    assert out == reply and not f, f


def test_reassurance_does_not_hide_a_promise():
    out, f = refine_text("Don't worry, you will get a guaranteed job.", DATA["grounding"], "en-IN")
    assert f and f[0].kind == "promise"


def test_same_idea_in_another_script_counts_as_grounded():
    ground = "We give a 10% early-bird discount till 31st December."
    out, f = refine_text("ఈ నెల జాయిన్ అయితే డిస్కౌంట్ ఉంది అండి.", ground, "te-IN")
    assert not f and out.startswith("ఈ నెల")


def test_customer_allowed_and_blocked_phrases():
    allow = CustomerRules(enabled=True, allowed_phrases=["100% placement assistance"])
    out, f = refine_text("We give 100% placement assistance.", "x", "en-IN", allow)
    assert out == "We give 100% placement assistance." and not f
    block = CustomerRules(enabled=True, blocked_phrases=["same day admission"])
    out, f = refine_text("We have same day admission. Call us.", "x", "en-IN", block)
    assert f[0].kind == "blocked" and out.startswith(G.confirm_line("en-IN"))


def test_customer_own_confirm_wording():
    r = CustomerRules(enabled=True, confirm={"en-IN": "Our counsellor will confirm."})
    out, _ = refine_text("It is guaranteed.", "x", "en-IN", r)
    assert out.strip() == "Our counsellor will confirm."


def test_rules_from_agent_settings(monkeypatch):
    monkeypatch.delenv("RESPONSE_BRAIN_ENABLED", raising=False)
    assert rules_for({}).enabled is False                      # off unless switched on
    monkeypatch.setenv("RESPONSE_BRAIN_ENABLED", "true")
    assert rules_for({}).enabled is True
    assert rules_for({"response_brain": {"enabled": False}}).enabled is False   # one agent can opt out
    r = rules_for({"response_brain": {"allowed_phrases": ["Free Demo"], "blocked_phrases": ["X"]}})
    assert r.allowed_phrases == ["free demo"] and r.blocked_phrases == ["x"]


def test_skills_added_once_and_only_when_on(monkeypatch):
    monkeypatch.delenv("RESPONSE_BRAIN_SKILLS", raising=False)
    assert add_skills("BASE", {}) == "BASE"
    on = {"response_brain": {"skills": True}}
    once = add_skills("BASE", on)
    assert "MANAGEMENT AND REASONING" in once and "SALES SKILL" in once and "CLEAR SPOKEN WORDING" in once
    assert add_skills(once, on) == once
    assert add_skills("BASE\n### ADVISOR STYLE\n...", on) == "BASE\n### ADVISOR STYLE\n..."   # new agents already have it
    assert len(skills_block()) < 7800 and "READ THE CALLER" in skills_block()


def test_streamed_pieces_leave_at_the_same_points_as_the_voice():
    """Token-by-token stream: whole sentences come out as soon as they end; nothing is held back after that."""
    r = ReplyRefiner(grounding=DATA["grounding"].lower(), language="en-IN", rules=CustomerRules(enabled=True))
    text = "Sure. The Data Science fee is 45,000 rupees. Shall I book a demo?"
    released = []
    for tok in text.split(" "):
        piece = r.feed(tok + " ")
        if piece:
            released.append(piece)
    released.append(r.flush())
    assert released[0] == "Sure. " and released[1] == "The Data Science fee is 45,000 rupees. "
    assert "".join(released).strip() == text


def test_first_piece_released_at_a_pause_like_the_voice():
    r = ReplyRefiner(grounding="x", language="en-IN", rules=CustomerRules(enabled=True))
    out = r.feed("Our Data Science course covers Python, statistics, machine learning, and a live project")
    assert out and out.endswith(", ") and len(out) >= 60


def test_checker_is_fast():
    r = ReplyRefiner(grounding=(DATA["grounding"] * 40).lower(), language="te-IN", rules=CustomerRules(enabled=True))
    sentence = "డేటా సైన్స్ కోర్సు ఫీజు 45,000 రూపాయలు అండి, ప్లేస్‌మెంట్ అసిస్టెన్స్ కూడా ఉంది. "
    t0 = time.perf_counter()
    for _ in range(200):
        r.replaced = False
        r._check(sentence)
    per_sentence_ms = (time.perf_counter() - t0) * 1000 / 200
    assert per_sentence_ms < 2.0, per_sentence_ms


# Instructions shaped like a real agent's: facts, a "not known" list and "never" rules that NAME the risky words.
REAL_SHAPE = """### 4. VERIFIED FACTS (use only these; never invent anything else)
- Fee: Rs 2,00,000 for each course. Advance Rs 50,000.
- Support listed: resume building, free English communication skills support, and job assistance until the learner gets a job.
### 5. NOT KNOWN (say the team will confirm)
Course duration, refund policy, EMI or loans, discounts, scholarships.
### 6. RULES THAT MUST NEVER BE BROKEN
- Never promise a guaranteed job, salary or offer letter.
### 7. TONE
- Never over-promise results: no "definitely", "surely", "100%".
"""


@pytest.mark.parametrize("lang,reply,kind", [
    ("en-IN", "You will get a guaranteed job after this course.", "promise"),
    ("te-IN", "మీకు 100% ఉద్యోగం వస్తుంది అండి.", "promise"),
    ("en-IN", "There is a special discount if you join this week.", "offer"),
    ("te-IN", "ఈ నెల స్కాలర్‌షిప్ కూడా ఇస్తాము అండి.", "offer"),
])
def test_rules_that_name_a_promise_do_not_allow_it(lang, reply, kind):
    out, f = refine_text(reply, REAL_SHAPE, lang)
    assert f and f[0].kind == kind, f


@pytest.mark.parametrize("lang,reply", [
    ("en-IN", "We also give free English communication skills support."),
    ("te-IN", "ఇంగ్లీష్ కమ్యూనికేషన్ స్కిల్స్ సపోర్ట్ ఉచితంగా ఇస్తాము అండి."),
    ("en-IN", "Each course is Rs 2,00,000, and the advance is Rs 50,000."),
    ("en-IN", "Feel free to call us any time."),
])
def test_real_facts_still_pass(lang, reply):
    out, f = refine_text(reply, REAL_SHAPE, lang)
    assert out == reply and not f, f


# --- goodbye, identity and back-to-back questions ---
from types import SimpleNamespace

from app.conversation.router import FastQueryRouter


def _session(**sc):
    return SimpleNamespace(speech_config=sc)


def test_goodbye_uses_contact_number_and_no_english_tail():
    s = _session(custom_settings={"contact_number": "8179645268"})
    te = FastQueryRouter.goodbye_for(s, "te-IN")
    assert te == "మాట్లాడినందుకు ధన్యవాదాలు అండి, ఏమైనా సందేహం ఉంటే 8179645268 కి కాల్ చేయండి."
    assert "All the best" not in te
    assert "8179645268" in FastQueryRouter.goodbye_for(s, "en-IN")


def test_goodbye_prefers_agent_own_message_then_plain_fallback():
    assert FastQueryRouter.goodbye_for(_session(goodbye_message="See you!"), "te-IN") == "See you!"
    plain = FastQueryRouter.goodbye_for(_session(), "te-IN")
    assert plain.startswith("మాట్లాడినందుకు ధన్యవాదాలు అండి") and "All the best" not in plain


def test_no_second_question_in_a_row():
    r = ReplyRefiner(grounding="x", language="te-IN", rules=CustomerRules(enabled=True))
    r.no_question = True
    out = r.feed("ప్రతి కోర్సుకి ఫీజు రెండు లక్షల రూపాయలు అండి. మీకు ఏ కోర్సు గురించి చెప్పమంటారు? ") + r.flush()
    assert out.strip() == "ప్రతి కోర్సుకి ఫీజు రెండు లక్షల రూపాయలు అండి."


def test_first_sentence_question_is_kept_and_normal_questions_allowed():
    r = ReplyRefiner(grounding="x", language="te-IN", rules=CustomerRules(enabled=True))
    r.no_question = True
    q = "మీరు Okta కోర్సు గురించి అడుగుతున్నారా అండి? "
    assert (r.feed(q) + r.flush()) == q                     # a clarifying question on its own stays
    r2 = ReplyRefiner(grounding="x", language="te-IN", rules=CustomerRules(enabled=True))
    t = "ఫీజు రెండు లక్షలు అండి. ఏ కోర్సు గురించి చెప్పమంటారు?"
    assert (r2.feed(t) + r2.flush()) == t                   # previous reply had no question: allowed


def test_exclamations_are_spoken_calmly():
    out, f = refine_text("Great choice! We have five courses!! Shall I share the fee?", "x", "en-IN")
    assert "!" not in out and out.startswith("Great choice. We have five courses.") and not f


def test_session_goodbye_uses_contact_number():
    from app.session.state import SessionState
    s = SessionState(session_id="t", organization_id="o", agent_id="a")
    s.speech_config = {"custom_settings": {"contact_number": "8179645268"}}
    s.preferred_language = "te-IN"
    assert s.get_goodbye_text() == "మాట్లాడినందుకు ధన్యవాదాలు అండి, ఏమైనా సందేహం ఉంటే 8179645268 కి కాల్ చేయండి."
    s2 = SessionState(session_id="t2", organization_id="o", agent_id="a")
    s2.preferred_language = "te-IN"
    assert "All the best" not in s2.get_goodbye_text()


@pytest.mark.parametrize("text,expected", [
    ("నేను బిజీగా ఉన్నా, త్వరగా చెప్పండి ఏంటి విషయం.", 0),
    ("త్వరగా చెప్పండి", 0),
    ("जल्दी बताइए", 0),
    ("I'm busy, tell me quickly", 0),
    ("కొంచెం త్వరగా మాట్లాడండి", 1),
    ("please speak faster", 1),
    ("नेम्मदिగా", 0),
    ("నెమ్మదిగా మాట్లాడండి", -1),
])
def test_speed_request_only_for_voice_speed(text, expected):
    assert FastQueryRouter.speed_request(text) == expected


def test_outbound_greeting_per_language_and_inbound_unchanged():
    from app.session.state import SessionState
    og = {"te-IN": "నమస్కారం అండి, నేను మాయ… కాల్ చేస్తున్నాను.", "en-IN": "Hello, this is Maya…"}
    s = SessionState(session_id="o1", organization_id="o", agent_id="a")
    s.speech_config = {"custom_settings": {"outbound_greeting": og}}
    s.greeting_message = "నమస్కారం అండి, నేను మాయ. మీకు ఎలా సహాయం చేయగలను?"
    s.call_direction = "callback"
    assert s.get_greeting_text("te-IN") == og["te-IN"]
    assert s.get_greeting_text("en-IN") == og["en-IN"]
    assert s.get_greeting_text("hi-IN") in (og["te-IN"], og["en-IN"])     # no Hindi one: main language
    s.call_direction = "inbound"
    assert s.get_greeting_text("te-IN") == s.greeting_message
    s2 = SessionState(session_id="o2", organization_id="o", agent_id="a")
    s2.greeting_message = "Welcome"
    s2.call_direction = "callback"
    assert s2.get_greeting_text("en-IN") == "Welcome"                      # no setting: unchanged


def test_outbound_greeting_uses_listed_name():
    from app.session.state import SessionState
    s = SessionState(session_id="o3", organization_id="o", agent_id="a")
    s.speech_config = {"custom_settings": {
        "outbound_greeting": {"te-IN": "నమస్కారం అండి, నేను మాయ."},
        "outbound_greeting_named": {"te-IN": "నమస్కారం {name} గారు, నేను మాయ."}}}
    s.call_direction = "callback"
    assert s.get_greeting_text("te-IN") == "నమస్కారం అండి, నేను మాయ."
    s.visitor_name = "  రవి   కుమార్ "
    assert s.get_greeting_text("te-IN") == "నమస్కారం రవి కుమార్ గారు, నేను మాయ."


def test_callback_greeting_for_agreed_callbacks():
    from app.session.state import SessionState
    s = SessionState(session_id="o4", organization_id="o", agent_id="a")
    s.speech_config = {"custom_settings": {"outbound_greeting": {"te-IN": "OUT"}, "callback_greeting": {"te-IN": "CB"}}}
    s.call_direction = "callback"
    assert s.get_greeting_text("te-IN") == "OUT"
    s.callback_reason = "customer_requested"
    assert s.get_greeting_text("te-IN") == "CB"


def test_now_in_india_line():
    from datetime import datetime, timezone
    from app.conversation.manager import now_in_india_line
    line = now_in_india_line(datetime(2026, 12, 15, 13, 26, tzinfo=timezone.utc))
    assert line.strip() == "Now in India: Tuesday, 15 December 2026, 6:56 PM."


def test_learned_lessons_added_safely():
    from app.brain.skills import add_skills, lessons_block
    cs = {"learned_lessons": [{"text": "Answer a why question with the reason that matters to the caller 100%."},
                              {"text": "short"}, "Never repeat a point already made; give a new one."],
          "response_brain": {"skills": False}}
    block = lessons_block(cs)
    assert "LESSONS FROM PAST CALLS" in block and "100" not in block and "short" not in block
    assert block.count("\n- ") == 2
    once = add_skills("BASE", cs)
    assert add_skills(once, cs) == once
    assert lessons_block({**cs, "response_brain": {"learn": False}}) == ""
    assert lessons_block({}) == ""


def test_hello_before_greeting_gets_the_greeting():
    from app.conversation.router import FastQueryRouter as FastRouter, greeting_heard
    from app.session.state import SessionState
    s = SessionState(session_id="g1", organization_id="o", agent_id="a")
    s.speech_config = {"custom_settings": {"outbound_greeting": {"te-IN": "OUTBOUND GREETING"}}}
    s.call_direction = "outbound"
    assert not greeting_heard(s)
    assert FastRouter.get_receptionist_response("conversational_hello", "te-IN", s) == "OUTBOUND GREETING"
    s.append_message(role="assistant", content="OUTBOUND GREETING")
    assert greeting_heard(s)
    assert FastRouter.get_receptionist_response("conversational_hello", "te-IN", s) == "హలో అండి, చెప్పండి."



def test_inbound_greeting_follows_language():
    from app.session.state import SessionState
    s = SessionState(session_id="lg1", organization_id="o", agent_id="a")
    s.greeting_message = "నమస్కారం అండి, నేను మాయ."
    s.speech_config = {"custom_settings": {}}
    assert s.get_greeting_text("te-IN") == "నమస్కారం అండి, నేను మాయ."
    en = s.get_greeting_text("en-IN")
    assert "నమస్కారం" not in en and en.startswith("Hello")
    s.speech_config = {"custom_settings": {"welcome_messages": {"en-IN": "Hello, this is Maya.", "hi-IN": "नमस्ते जी"}}}
    assert s.get_greeting_text("en-IN") == "Hello, this is Maya."
    assert s.get_greeting_text("hi-IN") == "नमस्ते जी"
    assert s.get_greeting_text("te-IN") == "నమస్కారం అండి, నేను మాయ."
