from datetime import date, datetime

import pytest

from app.conversation.slot_check import IST, asked_day, asked_time, check_line

NOW = datetime(2026, 12, 22, 21, tzinfo=IST)
i = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=IST).isoformat()
S = {"Dr Rao": [[i(23, 10), i(23, 12, 40)], [i(23, 17), i(23, 17, 40)], [i(24, 15), i(24, 17, 40)]], "Dr Devi": [[i(23, 9), i(23, 10, 40)]]}


@pytest.mark.parametrize("text,want", [
    ("tomorrow at 3 in the afternoon", (15, 0)), ("at 11 AM", (11, 0)), ("5 in the evening", (17, 0)), ("5:30 pm", (17, 30)), ("at 5:30", (17, 30)),
    ("tomorrow at noon", (12, 0)), ("12 noon", (12, 0)), ("at three o'clock", (15, 0)), ("half past four", (16, 30)), ("at 10", (10, 0)),
    ("మధ్యాహ్నం 3 గంటలకి", (15, 0)), ("ఉదయం పది గంటలకి", (10, 0)), ("సాయంత్రం మూడున్నరకి", None), ("कल शाम 4 बजे", (16, 0)), ("सुबह साढ़े दस बजे", (10, 30)),
    ("after 5 pm", None), ("at 3 or at 4", None), ("I have 2 children", None), ("a 2 BHK flat", None), ("9876543210", None), ("I am 45 years old", None),
    ("9 am or 5 pm", None), ("budget is at 65 lakhs", None),
])
def test_time(text, want):
    got = asked_time(text)
    assert got == want or (text.startswith("సాయంత్రం మూడు") and got in (None, (15, 30)))


def test_day():
    t = date(2026, 12, 22)
    assert asked_day("day after tomorrow", t).day == 24 and asked_day("రేపు", t).day == 23 and asked_day("शुक्रवार को", t).day == 25
    assert asked_day("hello", t) is None and asked_day("monday or friday", t) is None


def test_answer():
    a = check_line(S, ["Can I see Dr Rao tomorrow at 3 in the afternoon?"], NOW)
    assert "Dr Rao is NOT available (nearest that day: 12:40 PM or 5 PM)" in a and "Dr Devi is NOT available (nearest that day: 10:40 AM)" in a
    assert "Dr Rao IS available" in check_line(S, ["tomorrow", "at 12 noon"], NOW)      # the day came earlier
    assert "Dr Rao IS available" in check_line(S, ["tomorrow at 3 pm", "then day after tomorrow"], NOW)
    assert "nothing that day" in check_line(S, ["friday at 10 am"], NOW)


def test_silent_when_unclear():
    assert check_line(S, ["tomorrow at 3 pm", "my name is Ravi"], NOW) == ""
    assert check_line(S, ["tomorrow"], NOW) == "" and check_line({}, ["tomorrow at 3 pm"], NOW) == "" and check_line(None, ["x"], NOW) == ""
