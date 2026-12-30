"""Marketing-review homework: correct call outcomes, opt-outs, TRAI calling hours, thought-to-text fallback."""
from datetime import time

import pytest

from app.services.call_outcome import classify_call_outcome, customer_number_for
from app.services.campaign_eligibility import clamp_to_trai_window


def label(turns, dur=60, status="completed"):
    return classify_call_outcome(turns, dur, status)["label"]


@pytest.mark.parametrize("text", [
    "Please don't call me again", "remove my number", "మళ్ళీ కాల్ చేయకండి", "నా నంబర్ తీసేయండి", "मुझे दोबारा कॉल मत करो",
])
def test_opt_out_in_three_languages(text):
    assert label([("agent", "నమస్కారం"), ("caller", text)]) == "opted_out"


@pytest.mark.parametrize("text", ["I am not interested", "నాకు ఇంట్రెస్ట్ లేదు", "naaku interest ledu", "मुझे दिलचस्पी नहीं है"])
def test_not_interested(text):
    assert label([("caller", text)]) == "not_interested"


@pytest.mark.parametrize("text", ["call me back in the evening", "ఇప్పుడు బిజీగా ఉన్నా, తర్వాత కాల్ చేయండి", "अभी बिज़ी हूँ, बाद में कॉल करो"])
def test_callback_requested(text):
    assert label([("caller", text)]) == "callback_requested"


def test_interested_when_asking_fees_or_joining():
    assert label([("caller", "Okta fee entha?"), ("agent", "two lakh"), ("caller", "ఎలా జాయిన్ అవ్వాలి?")]) == "interested"


def test_short_hang_up_is_not_called_not_interested():
    # A 6-second call with one unclear word is treated as a possible dropped signal, never as "not interested".
    assert label([("agent", "నమస్కారం అండి"), ("caller", "హలో")], dur=6) == "dropped_early"


def test_silent_caller_and_phone_statuses():
    assert label([("agent", "నమస్కారం అండి")]) == "no_conversation"
    assert label([], dur=0, status="no_answer") == "no_answer"
    assert label([], dur=0, status="busy") == "busy"


def test_opt_out_beats_interest():
    assert label([("caller", "fee entha?"), ("caller", "actually don't call me again")]) == "opted_out"


def test_customer_number_inbound_vs_outbound():
    class C:  # minimal call-like object
        def __init__(self, d):
            self.direction, self.caller_number, self.receiver_number = d, "+919000000001", "+914045903897"
    assert customer_number_for(C("inbound")) == "+919000000001"
    assert customer_number_for(C("outbound")) == "+914045903897"


def test_calling_window_never_outside_trai_hours():
    assert clamp_to_trai_window(time(7, 0), time(23, 0)) == (time(9, 0), time(21, 0))
    assert clamp_to_trai_window(time(10, 0), time(19, 0)) == (time(10, 0), time(19, 0))


def test_writer_fallback_has_opt_out_and_identity():
    from app.api.v1.assist import _template
    for lang in ("te-IN", "en-IN", "hi-IN"):
        r = _template("free dental check-up this Sunday", "Smile Clinic", "Maya", lang)
        assert "STOP" in r.whatsapp_message
        assert "Smile Clinic" in r.call_opening and "Maya" in r.call_opening
        assert 3 <= len(r.call_points) <= 5
