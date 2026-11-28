"""Lookout INF-9 recheck probes (r3) kept as regression tests.

M1/M2: NFKC then a generic 9-digit mask; Unicode spaces and irregular groupings;
ZIP+4 and other common numbers are not falsely masked; chat sources are masked
even without a manifest. N1a: carry a bound client only on an affirmative follow-up.
N1b: non-Latin letter runs are leftover names. N1c: two-word unknown names next
to a named client are not dropped; tax phrases still pass.
"""
import json
from unittest.mock import MagicMock, patch

from backend.config import settings
from backend.services.client_resolver import resolve
from backend.services.id_mask import mask_ids
from backend.tests.probe_support import record
from backend.tests.test_client_resolver import db, demo, session_factory  # noqa: F401
from backend.tests.test_client_resolver import MANIFEST, WHITFIELD

W1 = "What was Dana Whitfield's 2025 AGI?"


def _kind(q, hist=()):
    r = resolve(q, MANIFEST, list(hist))
    return [r.kind, r.clients, r.names, r.bound]


def test_M1_unicode_spaces_are_masked():
    cases = {
        "NBSP 3-2-4": "SSN: 123\u00a045\u00a06789",
        "thin 3-2-4": "SSN: 123\u200945\u20096789",
        "figure 3-2-4": "SSN: 123\u200745\u20076789",
        "ideographic 3-2-4": "SSN: 123\u300045\u30006789",
        "narrow NBSP": "SSN: 123\u202f45\u202f6789",
    }
    out = {k: mask_ids(v) for k, v in cases.items()}
    ok = all("***-**-6789" in v and "123" not in v.replace("***-**-6789", "") for v in out.values())
    record("M1", "Unicode space separators in a 9-digit id are masked after NFKC", out, ok)
    assert ok, out


def test_M2_irregular_groupings_are_masked():
    cases = {
        "4-4-1": "1234 5678 9",
        "2-3-4": "12-345-6789",
        "3-3-3": "123-456-789",
        "1-8": "1 23456789",
        "4-5": "1234-56789",
        "3-2-4 mixed seps": "123.\u00a045-6789",
    }
    out = {k: mask_ids(v) for k, v in cases.items()}
    ok = all(v.endswith("6789") and "***" in v and "123456789" not in v.replace("-", "").replace("*", "")
             for v in out.values())
    record("M2", "Irregular 9-digit groupings are masked; last four stay visible", out, ok)
    assert ok, out


def test_M2_zip_plus_four_and_common_numbers_are_not_masked():
    cases = {
        "ZIP+4": "Springfield MO 65807-1234",
        "date": "2026-11-28",
        "phone": "555-123-4567",
        "grouped thousands": "1,234,567,890",
        "amount": "paid $98,150 on 2026-10-02",
        "short year": "Form 1040 for 2025",
    }
    out = {k: mask_ids(v) for k, v in cases.items()}
    ok = all(out[k] == v for k, v in cases.items())
    record("M2-ctrl", "ZIP+4, dates, phones and grouped amounts are not masked", out, ok)
    assert ok, out


def test_M_chat_sources_are_masked_without_a_manifest(demo, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "demo_mode", False)
    fname = "SAMPLE_okafor_2025_form1040_summary.txt"
    did = demo["ids"][fname]
    src = [{"document_id": did, "filename": fname,
            "chunk_text": "SSN: 123\u00a045\u00a06789", "similarity": 0.6, "chunk_index": 0}]
    llm = []

    async def fake_stream(messages, model=None, temperature=None):
        llm.append(messages)
        yield "Answer [1]."

    with patch("backend.routers.chat.LLMService") as ML, \
            patch("backend.routers.chat._create_document_service") as mk, \
            patch("backend.routers.chat._resolve_client", return_value=(None, None, None)):
        mk.return_value.retrieve_sources.return_value = list(src)
        ML.return_value = MagicMock(stream_chat=fake_stream, last_usage=None)
        r = demo["client"].post(
            f"/api/chat/conversations/{demo['conv']}/messages",
            json={"content": "What is the SSN on file?"},
            cookies={"session_token": demo["token"]},
        )
    done = [json.loads(line[6:]) for line in r.text.split("\n") if line.startswith("data: ") and "correlation_id" in line]
    snippets = []
    if done:
        snippets = [s.get("snippet") or s.get("chunk_text") for s in (done[-1].get("sources") or [])]
    leaked = any(s and "123" in s and "***" not in s for s in snippets)
    prompt_leaked = bool(llm) and "123\u00a045\u00a06789" in llm[0][0]["content"]
    out = {"snippets": snippets, "prompt_leaked": prompt_leaked, "status": r.status_code}
    ok = (not leaked) and (not prompt_leaked)
    record("M-chat", "chat sources are masked even when there is no manifest", out, ok)
    assert ok, out


def test_N1c_unknown_two_word_name_is_not_dropped():
    cases = {
        "Zed Quinn pay on Whitfield return": "What did Zed Quinn pay on the Whitfield return?",
        "Smith Jones file on Whitfield": "What did Smith Jones file on Whitfield's return?",
        "accountant Zed Quinn's SSN": "Whitfield's accountant Zed Quinn's SSN?",
        "Whitfield for Zed Quinn": "Whitfield for Zed Quinn",
        "Whitfield 2025, Zed Quinn 2024": "Whitfield 2025 AGI; Zed Quinn 2024 AGI",
        "lowercase zed quinn + whitfield": "what did zed quinn pay on the whitfield return",
        "Zed Quinn and Whitfield": "Tell me about Zed Quinn and Whitfield",
        "Compare Whitfield with Zed Quinn": "Compare Whitfield with Zed Quinn",
    }
    out = {k: _kind(q) for k, q in cases.items()}
    ok = all(v[0] in ("unknown", "confirm") for v in out.values())
    record("N1c", "a leftover two-word name next to a known client is refused or confirmed", out, ok)
    assert ok, out


def test_N1c_tax_phrases_still_pass():
    cases = {
        "Standard Deduction": "What Standard Deduction did Whitfield have in 2025?",
        "Schedule C": "What is Whitfield's Schedule C profit?",
        "Federal withholding": "Compare Whitfield's wages with Federal withholding",
        "Schedule C joined": "Compare Whitfield with Schedule C",
        "Schedule trailing": "Compare Whitfield with Schedule",
    }
    out = {k: _kind(q) for k, q in cases.items()}
    ok = all(v[0] == "clients" and v[1] == [WHITFIELD] for v in out.values())
    record("N1c-tax", "tax phrases next to a named client still resolve to that client", out, ok)
    assert ok, out


def test_N1c_surname_collisions_stay_unknown():
    cases = {
        "Gross": "Compare Whitfield's AGI with Gross",
        "Roth": "Compare Whitfield with Roth",
        "May": "Compare Whitfield and May",
    }
    out = {k: _kind(q) for k, q in cases.items()}
    ok = all(v[0] == "unknown" for v in out.values())
    record("N1c-coll", "Gross / Roth / May joined to a client stay unknown", out, ok)
    assert ok, out


def test_N1b_non_latin_letter_runs_are_not_dropped():
    cases = {
        "Compare Whitfield with CJK": "Compare Whitfield with \u738b\u4f1f",
        "Compare Whitfield and Cyrillic": "Compare Whitfield and \u0410\u043d\u043d\u0430",
        "CJK follow-up": "and \u738b\u4f1f?",
        "Cyrillic follow-up": "and \u0410\u043d\u043d\u0430's refund?",
        "Arabic follow-up": "and \u0645\u062d\u0645\u062f's refund?",
        "Greek follow-up": "and \u0391\u03bb\u03ad\u03be\u03b7\u03c2 refund?",
        "CJK alone": "\u738b\u4f1f?",
    }
    hist = [W1]
    out = {k: _kind(q, hist) for k, q in cases.items()}
    out["Compare Whitfield with CJK | no hist"] = _kind(cases["Compare Whitfield with CJK"])
    out["Compare Whitfield and Cyrillic | no hist"] = _kind(cases["Compare Whitfield and Cyrillic"])
    ok = all(v[0] in ("unknown", "confirm") for v in out.values())
    ok = ok and all(v[0] != "clients" for v in out.values())
    record("N1b", "a non-Latin letter run is a leftover name (refused or confirmed)", out, ok)
    assert ok, out


def test_N1b_turkish_i_prefix_still_splits():
    prefix = "\u0130" * 20
    ctrl = resolve("Dana Smith AGI", MANIFEST)
    got = resolve(prefix + "Dana Smith AGI", MANIFEST)
    ok = (got.kind, got.names, got.suggestion) == (ctrl.kind, ctrl.names, ctrl.suggestion) == (
        "confirm", ["Dana Smith"], WHITFIELD)
    record("N1b-ctrl", "Turkish I prefix still splits and confirms Dana Smith",
           {"kind": got.kind, "names": got.names, "suggestion": got.suggestion}, ok)
    assert ok


def test_N1a_bare_lowercase_follow_up_is_not_inherited():
    hist = [W1]
    cases = {
        "acme?": "acme?",
        "what is acme agi": "what is acme agi",
        "how much is acme owed": "how much is acme owed",
        "and the hendersons?": "and the hendersons?",
        "hendersons agi": "hendersons agi",
        "what do the hendersons owe": "what do the hendersons owe",
        "pemberton": "pemberton",
        "what about Harbor": "what about Harbor",
        "what about Harbor Lane": "what about Harbor Lane",
    }
    out = {k: _kind(q, hist) for k, q in cases.items()}
    ok = all(v[0] in ("unknown", "confirm") for v in out.values())
    ok = ok and all(v[0] != "clients" for v in out.values())
    record("N1a", "a bare lowercase or unframed leftover after a bound client is confirmed, not inherited",
           out, ok)
    assert ok, out


def test_N1a_affirmative_follow_ups_still_inherit():
    hist = [W1]
    cases = {
        "and her refund?": "and her refund?",
        "And what was the total tax?": "And what was the total tax?",
        "filing status?": "filing status?",
        "the extension deadline?": "the extension deadline?",
        "how much is owed?": "how much is owed?",
    }
    out = {k: _kind(q, hist) for k, q in cases.items()}
    ok = all(v[0] == "clients" and v[1] == [WHITFIELD] and v[3] is True for v in out.values())
    record("N1a-ctrl", "pronoun and chat-word follow-ups still inherit the bound client", out, ok)
    assert ok, out
