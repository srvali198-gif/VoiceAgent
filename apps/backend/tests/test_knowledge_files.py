"""Knowledge uploads: category mapping to allowed values, file types, Word/Excel text extraction, storage optional."""

import io
import zipfile

import httpx
import pytest

from app.core.config import settings
from app.services.knowledge import extract_text_from_file
from app.services.knowledge_files import normalize_category, source_type_for, storage_configured, store_original_file


@pytest.mark.parametrize("label,cat", [
    ("Product Specifications & Architecture", "general"),
    ("general", "general"), ("Fees", "fees"), ("Fee Structure 2026", "fees"), ("Campus Placements", "placements"),
    ("B.Tech Courses", "courses"), ("Admission Process", "admissions"), ("Hostel & Transport", "hostel"),
    ("Exam Rules", "policy"), ("", "general"), ("Scholarships", "fees"),
])
def test_category_maps_to_allowed(label, cat):
    assert normalize_category(label)[0] == cat


@pytest.mark.parametrize("name,st", [("a.pdf", "pdf"), ("A.DOCX", "docx"), ("b.xlsx", "csv"), ("c.csv", "csv"),
                                     ("d.txt", "txt"), ("e.md", "txt"), ("f.doc", None), ("g.xls", None), ("noext", None)])
def test_allowed_file_types(name, st):
    assert source_type_for(name) == st


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    return buf.getvalue()


def test_docx_text_is_read():
    doc = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
           '<w:p><w:r><w:t>B.Tech CSE fee is </w:t></w:r><w:r><w:t>Rs 1,20,000.</w:t></w:r></w:p>'
           '<w:p><w:r><w:t>Hostel available.</w:t></w:r></w:p></w:body></w:document>')
    text = extract_text_from_file(_zip({"word/document.xml": doc}), "Info.docx")
    assert text == "B.Tech CSE fee is Rs 1,20,000.\nHostel available."


def test_xlsx_rows_are_read():
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    shared = f'<sst {ns}><si><t>Course</t></si><si><t>Fee</t></si><si><t>CSE</t></si></sst>'
    sheet = (f'<worksheet {ns}><sheetData>'
             '<row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
             '<row><c t="s"><v>2</v></c><c><v>120000</v></c></row></sheetData></worksheet>')
    text = extract_text_from_file(_zip({"xl/sharedStrings.xml": shared, "xl/worksheets/sheet1.xml": sheet}), "fees.xlsx")
    assert text == "Course | Fee\nCSE | 120000"


def test_storage_is_off_with_placeholder_key(monkeypatch):
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://abc.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "placeholder_service_role_key")
    assert storage_configured() is False


async def test_storage_upload_creates_private_bucket_when_missing(monkeypatch):
    from uuid import uuid4
    monkeypatch.setattr(settings, "SUPABASE_URL", "https://abc.supabase.co")
    monkeypatch.setattr(settings, "SUPABASE_SERVICE_ROLE_KEY", "service-key")
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        if req.url.path.startswith("/storage/v1/object/") and len([c for c in calls if c[1].startswith("/storage/v1/object/")]) == 1:
            return httpx.Response(404, json={"error": "Bucket not found"})
        if req.url.path == "/storage/v1/bucket":
            assert b'"public": false' in req.content or b'"public":false' in req.content
            return httpx.Response(200, json={"name": "knowledge-documents"})
        return httpx.Response(200, json={"Key": "ok"})

    path = await store_original_file(uuid4(), "College Info.pdf", b"%PDF-1", "application/pdf", transport=httpx.MockTransport(handler))
    assert path.startswith("supabase://knowledge-documents/") and path.endswith("_College_Info.pdf")
    assert [c[0] for c in calls] == ["POST", "POST", "POST"]
