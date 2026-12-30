from types import SimpleNamespace as S

from app.conversation.calendar_booking import calendar_directive


def s(cal):
    return S(speech_config={"custom_settings": {"calendar": cal} if cal is not None else {}})


def test_no_calendar_changes_nothing():
    assert calendar_directive(s(None)) == "" and calendar_directive(S(speech_config=None)) == "" and calendar_directive(S()) == ""


def test_not_ready_never_claims_free():
    t = calendar_directive(s({"ready": False}))
    assert "Never say a time is free" in t and "Available start times" not in t


def test_ready_lists_times():
    t = calendar_directive(s({"ready": True, "minutes": 20, "free": "- Dr Rao: Wed 23 Dec 10 AM to 1 PM", "people": ["Dr Rao", "Dr Devi"]}))
    assert "Dr Rao: Wed 23 Dec" in t and "20 minutes each" in t and "which person" in t


def _say(text, appointments=True, asked="Which doctor would you like?"):
    from app.brain.customers import CustomerRules
    from app.brain.refiner import ReplyRefiner
    sysmsg = "You help callers." + ("\n\nAPPOINTMENTS (today is Tuesday" if appointments else "")
    r = ReplyRefiner.from_messages([{"role": "system", "content": sysmsg}], "en-IN", CustomerRules(enabled=True))
    r.no_question, r.previous_reply = True, asked
    return r.feed(text) + r.flush()


def test_times_and_confirm_question_are_spoken_on_calendar_calls():
    t = "Dr Rao is free tomorrow from 5 PM to 6 PM. Is 5 PM right?"
    assert _say(t) == t
    assert "free tomorrow" not in _say(t, appointments=False) and "?" not in _say(t, appointments=False)


def test_giveaways_and_other_questions_still_checked():
    assert "free laptop" not in _say("You get a free laptop.")
    assert "?" not in _say("Sure. Do you like music?")
    assert _say("Sure. Is 5 PM right?", asked="Is 5 PM right?").strip() == "Sure."
