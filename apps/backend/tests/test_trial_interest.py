import pytest
from app.services.call_outcome import classify_call_outcome


@pytest.mark.parametrize("text,expected", [
    ("what is the price?", "needs_review"),
    ("what facilities do you have?", "needs_review"),
    ("I am busy now", "needs_review"),
    ("Okay", "needs_review"),
    ("సమస్య ఉంది", "needs_review"),
    ("I want to join", "interested"),
    ("No thanks", "not_interested"),
    ("Don't call me back", "opted_out"),
    ("Call me tomorrow", "callback_requested"),
    ("", "no_conversation"),
])
def test_explicit_interest(text,expected):
    result=classify_call_outcome([("agent","Are you interested in this demo?"),("caller",text)],30,"completed")
    assert result["label"]==expected
