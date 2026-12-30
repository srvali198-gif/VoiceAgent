import asyncio
import io
import uuid

import pytest

from app.api.v1 import knowledge as kn
from app.core.exceptions import AppException


class _File:
    def __init__(self, name, data):
        self.filename = name
        self._d = data

    async def read(self):
        return self._d


def _run(name, data):
    return asyncio.run(kn.extract_agent_knowledge(uuid.uuid4(), _File(name, data), membership=None))


def test_extracts_text_file_and_collapses_blank_lines():
    res = _run("Sunrise KB.txt", b"Line one\n\n\n\nLine two is here\n")
    assert res.data["text"] == "Line one\n\nLine two is here"
    assert res.data["title"] == "Sunrise KB" and res.data["truncated"] is False


def test_truncates_long_text():
    res = _run("big.txt", ("x" * 100 + "\n").encode() * 400)
    assert res.data["truncated"] is True and res.data["chars"] == kn.AGENT_KNOWLEDGE_MAX_CHARS


def test_rejects_unsupported_and_empty():
    with pytest.raises(AppException):
        _run("a.exe", b"abc")
    with pytest.raises(AppException):
        _run("a.pdf", b"")


def test_pdf_with_text():
    pytest.importorskip("pypdf")
    # Build a 1-page PDF with text using reportlab if available, else skip
    rl = pytest.importorskip("reportlab.pdfgen.canvas")
    buf = io.BytesIO()
    c = rl.Canvas(buf)
    c.drawString(72, 720, "Cardiology OPD: Monday to Saturday, 9 AM to 1 PM")
    c.save()
    res = _run("hospital.pdf", buf.getvalue())
    assert "Cardiology OPD" in res.data["text"]
