"""SSN / ITIN / EIN masking (Lookout SF6, Plumb S7): one function, every demo surface."""
import json
import os
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402

from backend.models.document import Document  # noqa: E402
from backend.services.id_mask import mask_ids  # noqa: E402
from backend.tests.probe_support import SAMPLES, FakeVec  # noqa: E402
from backend.tests.test_client_resolver import db, demo, session_factory  # noqa: E402, F401


@pytest.mark.parametrize("raw,masked", [
    ("SSN: 000-00-1234", "SSN: ***-**-1234"),
    ("SSN 000 00 1234", "SSN ***-**-1234"),
    ("SSN 123456789", "SSN ***-**-6789"),
    ("SSN 123\u201345\u20136789", "SSN ***-**-6789"),  # en dash
    ("SSN 123\u201445\u20146789", "SSN ***-**-6789"),  # em dash
    ("SSN 000.00.1234", "SSN ***-**-1234"),
    ("SSN 000-00-\n1234", "SSN ***-**-1234"),  # split across a line
    ("x000-00-1234x", "x***-**-1234x"),
    ("ITIN 912-70-1234", "ITIN ***-**-1234"),
    ("EIN 98-0004321", "EIN **-***4321"),
    ("EIN 98 0004321", "EIN **-***4321"),
    ("SSN \uff10\uff10\uff10-\uff10\uff10-\uff11\uff12\uff13\uff14", "SSN ***-**-1234"),  # fullwidth digits
    ("https://x/?ssn=000-00-1234", "https://x/?ssn=***-**-1234"),
])
def test_ids_are_masked_in_every_format(raw, masked):
    assert mask_ids(raw) == masked


@pytest.mark.parametrize("text", ["Ref 2026-11-20", "paid $98,150 on 2026-10-02", "Form 1040 line 11 89,214 and 7,402",
                                  "Notice CP2000 total proposed amount due is $765", "Q2 payment $1,800 on 2026-06-13",
                                  "Springfield MO 65807-1234", "2026-11-28", "555-123-4567", "1,234,567,890"])
def test_dates_and_amounts_are_untouched(text):
    assert mask_ids(text) == text


@pytest.mark.parametrize("raw", [
    "SSN: 123\u00a045\u00a06789",
    "SSN: 123\u200945\u20096789",
    "SSN: 123\u200745\u20076789",
    "SSN: 123\u300045\u30006789",
    "1234 5678 9",
    "12-345-6789",
    "123-456-789",
    "1 23456789",
    "1234-56789",
])
def test_unicode_spaces_and_irregular_groupings_are_masked(raw):
    assert "***-**-6789" in mask_ids(raw)


def test_the_sample_corpus_only_changes_where_an_id_is():
    for f in sorted(SAMPLES.glob("SAMPLE_*.txt")):
        text = f.read_text()
        for before, after in zip(text.splitlines(), mask_ids(text).splitlines()):
            assert before == after or "SSN" in before or "EIN" in before, (f.name, before)


def test_chunk_viewer_masks_in_demo_mode(demo, db):
    did = demo["ids"]["SAMPLE_okafor_2025_form1040_summary.txt"]
    d = db.get(Document, did)
    d.chunk_count = 1
    db.commit()
    with patch("backend.services.document_service.DocumentService.get_chunk_text",
               return_value="Client: Samuel Okafor   SSN: 123456789 (fake)  EIN 98 0004321"):
        r = demo["client"].get(f"/api/documents/{did}/chunks/0", cookies={"session_token": demo["token"]})
    assert r.status_code == 200
    assert r.json()["text"] == "Client: Samuel Okafor   SSN: ***-**-6789 (fake)  EIN **-***4321"


def test_document_search_masks_in_demo_mode(demo):
    did = demo["ids"]["SAMPLE_okafor_2025_form1040_summary.txt"]
    meta = {"document_id": did, "chunk_index": 0, "filename": "x.txt", "collection_id": demo["col"]}
    store = FakeVec([{"text": "SSN 123 45 6789", "meta": meta}], lambda q, c: 0.6)
    with patch("backend.services.document_service.get_vector_client", return_value=store):
        r = demo["client"].post("/api/documents/search", json={"query": "ssn", "collection_ids": [demo["col"]]},
                                cookies={"session_token": demo["token"]})
    assert json.dumps(r.json()).count("***-**-6789") == 1 and "123 45 6789" not in json.dumps(r.json())


def test_the_chunk_viewer_masks_ids_even_when_demo_mode_is_off(demo, db, monkeypatch):
    from backend.config import settings
    monkeypatch.setattr(settings, "demo_mode", False)
    did = demo["ids"]["SAMPLE_okafor_2025_form1040_summary.txt"]
    d = db.get(Document, did)
    d.chunk_count = 1
    db.commit()
    with patch("backend.services.document_service.DocumentService.get_chunk_text", return_value="SSN 123456789"):
        r = demo["client"].get(f"/api/documents/{did}/chunks/0", cookies={"session_token": demo["token"]})
    assert r.json()["text"] == "SSN ***-**-6789"


@pytest.mark.parametrize("raw,last4", [
    ("000_00_1234", "1234"),
    ("000/00/1234", "1234"),
    ("000\n\n00\n\n1234", "1234"),
    ("000\r\n\r\n00\r\n\r\n1234", "1234"),
    ("000  -  00  -  1234", "1234"),
    ("000\u200b00\u200b1234", "1234"),
    ("00\u200b0-00-1234", "1234"),
    ("98_0004321", "4321"),
    ("98/0004321", "4321"),
])
def test_odd_separators_and_zero_width_are_masked(raw, last4):
    out = mask_ids("id " + raw)
    assert last4 in out
    assert "***-**-" in out or "**-***" in out
    assert "000" not in out and "98_" not in out and "98/" not in out


def test_dates_dollars_and_phones_are_not_masked():
    assert mask_ids("due 2026-11-20, paid $1,234,567, call 555-123-4567") == (
        "due 2026-11-20, paid $1,234,567, call 555-123-4567"
    )


@pytest.mark.parametrize("raw,masked", [
    ("Year 2025 123-45-6789", "Year 2025 ***-**-6789"),
    ("1099 123-45-6789", "1099 ***-**-6789"),
    ("Q4 2026 123-45-6789", "Q4 2026 ***-**-6789"),
    ("2026-11-28 123-45-6789", "2026-11-28 ***-**-6789"),
    ("11/28/2026 123-45-6789", "11/28/2026 ***-**-6789"),
])
def test_a_leading_year_or_date_does_not_shift_the_ssn_mask(raw, masked):
    """Lookout NEW-1: canonical 3-2-4 must win before the generic 9-digit rule."""
    assert mask_ids(raw) == masked
