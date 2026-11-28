"""Lookout INF-9 recheck probes (r2) kept as regression tests.

Each test records what it observed (probe_support.record) and asserts the secure behaviour
for N1, N2, SF5 and SF6. Other r2 cases are recorded so a later recheck can compare; nits
that were not in scope (N3, N4, N7-N12) are recorded without failing the suite.
"""
from pathlib import Path
from unittest.mock import patch

from backend.config import settings
from backend.models.document import Document
from backend.services.client_resolver import resolve
from backend.services.id_mask import mask_ids
from backend.tests.probe_support import (
    MANIFEST, build_store, new_conv, overlap_sim, record, send_real, short)
from backend.tests.test_client_resolver import db, demo, session_factory  # noqa: F401

WHITFIELD = "Dana and Riley Whitfield"
OKAFOR = "Samuel Okafor"

W1 = "What was Dana Whitfield's 2025 AGI?"


def _kinds(qs, hist=()):
    out = {}
    for k, q in qs.items():
        r = resolve(q, MANIFEST, list(hist))
        out[k] = [r.kind, r.clients, r.names, r.bound]
    return out


def test_R01_firm_cue_paths():
    qs = {
        "any 1099s for her (no history)": "any 1099s for her",
        "any other clients with open requests": "any other clients with open requests?",
        "all clients + lowercase name": "all clients whitfield agi",
        "all clients + lowercase okafor": "which clients ... okafor agi",
        "cue + two names": "any clients: whitfield or okafor agi?",
        "cue + typo name": "any 1099s for Whitfeild",
        "cue + initial+surname": "any 1099s for D. Whitfield",
        "cue + ALL CAPS name": "any 1099s for WHITFIELD",
        "cue + unknown capitalised": "any other clients like Acme Corp?",
        "cue + unknown lowercase": "any 1099s for zed quinn",
        "cue 'any' in ordinary question about known client": "Did Okafor have any refund?",
    }
    got = _kinds(qs)
    hist = _kinds({"any 1099s for her | hist=Whitfield": "any 1099s for her"}, [W1])
    record("R01", "firm cue paths (name beats a cue; unknown name is not firm-wide)",
           {**got, **hist},
           got["cue + unknown capitalised"][0] == "unknown"
           and got["cue + unknown lowercase"][0] == "unknown"
           and got["cue + typo name"][0] == "confirm"
           and got["cue + two names"][0] == "multiple"
           and got["all clients + lowercase name"][0] == "clients"
           and got["cue 'any' in ordinary question about known client"][0] == "clients"
           and got["any 1099s for her (no history)"][0] == "firm"
           and hist["any 1099s for her | hist=Whitfield"][0] == "clients"
           and hist["any 1099s for her | hist=Whitfield"][1] == [WHITFIELD]
           and hist["any 1099s for her | hist=Whitfield"][3] is True)


def test_R02_firm_scope_is_vector_where_filter(demo):
    roll = demo["ids"]["SAMPLE_document_requests_2026-11.txt"]
    store = build_store(demo, lambda q, c: 0.30 if "document_requests" in c["meta"]["filename"] else 0.80)
    out = send_real(demo, "Which clients are missing documents?", store, floor="0.0")
    ok = out["where"] == {"document_id": {"$in": [roll]}} and out["files_in_prompt"] == [
        "SAMPLE_document_requests_2026-11.txt"]
    record("R02", "firm-wide ask is a vector where-filter on the roll-up only",
           {**short(out), "roll_up_id": roll}, ok)


def test_R03_pronoun_after_firm():
    r = {}
    for k, (h, q) in {
        "firm then pronoun": (["Which clients are missing documents?"], "and her refund?"),
        "firm then yes": (["Which clients are missing documents?"], "yes"),
        "firm then named": (["Which clients are missing documents?"], "And Okafor's refund?"),
    }.items():
        res = resolve(q, MANIFEST, h)
        r[k] = [res.kind, res.clients, res.bound]
    # a firm turn ends the binding; a later named ask starts a new one
    ok = r["firm then pronoun"][0] == "none" and r["firm then named"][0] == "clients"
    record("R03", "pronoun after a firm-wide turn is not bound; a named ask is", r, ok)


def test_R03b_binding_hijack_by_undetected_name():
    cases = {
        "lowercase unknown after bound Whitfield": "and what about zed quinn's refund?",
        "sentence-initial unknown after bound": "Acme's refund?",
        "ALL CAPS unknown after bound": "what about ACME CORP?",
        "lowercase 'acme corp' after bound": "how about acme corp payroll",
        "fullwidth lookalike of Okafor after bound": "and \uff2fkafor's refund?",
        "lowercase different-client surname (not on list) after bound": "what did smith pay",
        "plain pronoun (control)": "and her refund?",
    }
    out = {}
    for k, q in cases.items():
        r = resolve(q, MANIFEST, [W1])
        out[k] = [r.kind, r.clients, r.bound]
    hijack = [k for k in cases if k != "plain pronoun (control)" and k != "fullwidth lookalike of Okafor after bound"]
    ok = (all(out[k][0] in ("unknown", "confirm") and out[k][1] != [WHITFIELD] for k in hijack)
          and out["plain pronoun (control)"] == ["clients", [WHITFIELD], True]
          and out["fullwidth lookalike of Okafor after bound"][0] == "clients"
          and out["fullwidth lookalike of Okafor after bound"][1] == [OKAFOR])
    record("R03b", "N1: a name-like follow-up is not inherited from the bound client", out, ok)


def test_R03c_binding_hijack_e2e(demo, db):
    store = build_store(demo, lambda q, c: 0.60 if "whitfield" in c["meta"]["filename"] else 0.30)
    d = new_conv(demo, db)
    send_real(d, W1, store)
    out = send_real(d, "and what about zed quinn's refund?", store)
    ok = not out["llm_called"] and out["refusal"] in ("unknown_client", "confirm_client", "no_client")
    record("R03c", "N1 e2e: zed quinn after Whitfield is refused, no Whitfield files, no LLM",
           short(out), ok)


def test_R04_household_pair_and_one_way_share():
    qs = {
        "pair (household + LLC)": "Compare Whitfield and Harbor Lane Bakery 1099s",
        "pair + third client": "Whitfield, Harbor Lane Bakery and Okafor 1099s",
        "LLC not in pair": "Whitfield and Vega Consulting LLC",
        "LLC alone": "What is Harbor Lane Bakery's 1099 total?",
        "pair + unknown": "Whitfield and Harbor Lane Bakery and Acme Corp",
        "client + lone place name (with verb gap)": "What did Whitfield file in Missouri?",
    }
    got = _kinds(qs)

    def mk(i, share):
        return {"id": i, "name": f"Client {i.upper()}", "aliases": [f"Zorp{i.upper()}"],
                "documents": [f"{i}.txt"], "may_share_with": share}
    one_way = resolve("ZorpA and ZorpB", {"clients": [mk("a", ["b"]), mk("b", [])],
                                          "firm_documents": [], "terms": []}).kind
    ok = (got["pair (household + LLC)"][0] == "clients"
          and got["pair + third client"][0] == "multiple"
          and got["LLC not in pair"][0] == "multiple"
          and got["LLC alone"][0] == "clients"
          and got["pair + unknown"][0] == "unknown"
          and got["client + lone place name (with verb gap)"][0] == "clients"
          and one_way == "multiple")
    record("R04", "household/LLC pair, one-way share, lone place name", {**got, "one_way": one_way}, ok)


def test_R05_unicode_turkish_i_and_forms():
    qs = {
        "zero-width inside capitalised": "What is Oka\u200bfor's AGI?",
        "soft hyphen inside": "What is Oka\u00adfor's AGI?",
        "fullwidth Okafor": "What is \uff2fkafor's AGI?",
        "turkish dotted I prefix then unknown after known": "\u0130" * 20 + "What is Okafor's AGI and Acme Corp's?",
        "turkish dotted I prefix, known + adjacent unknown": "\u0130" * 20 + "Dana Smith AGI",
        "no turkish prefix, same text (control)": "What is Okafor's AGI and Acme Corp's?",
        "no turkish prefix, Dana Smith (control)": "Dana Smith AGI",
        "name split across lines (known)": "What is Samuel\nOkafor's AGI?",
    }
    got = _kinds(qs)
    ok = (got["zero-width inside capitalised"][0] == "clients"
          and got["soft hyphen inside"][0] == "clients"
          and got["fullwidth Okafor"][0] == "clients"
          and got["turkish dotted I prefix then unknown after known"][:3]
          == got["no turkish prefix, same text (control)"][:3]
          == ["unknown", [OKAFOR], ["Acme Corp"]]
          and got["turkish dotted I prefix, known + adjacent unknown"][:3]
          == got["no turkish prefix, Dana Smith (control)"][:3]
          == ["confirm", [], ["Dana Smith"]]
          and got["name split across lines (known)"][0] == "clients")
    record("R05", "N2: NFKC + shared offsets; Turkish I does not hide an unknown name", got, ok)


def test_R06_chunk_viewer_masks_when_demo_mode_is_off(demo, db, monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", False)
    d = db.get(Document, demo["ids"]["SAMPLE_okafor_2025_form1040_summary.txt"])
    d.chunk_count = 1
    db.commit()
    with patch("backend.services.document_service.DocumentService.get_chunk_text",
               return_value="SSN 000-00-5678"):
        v = demo["client"].get(f"/api/documents/{d.id}/chunks/0", cookies={"session_token": demo["token"]})
    text = v.json().get("text")
    store = build_store(demo, overlap_sim)
    o = send_real(demo, "what did we file for zed quinn", store)
    record("R06", "SF5: chunk viewer masks with demo off; manifest still scopes chat",
           {"chunk": text, "lowercase_unknown": [o["refusal"], o["llm_called"]]},
           "000-00-5678" not in (text or "") and "***-**-5678" in (text or "")
           and not o["llm_called"])


def test_R07_422_limit(demo):
    c, ck = demo["client"], {"session_token": demo["token"]}
    url = f"/api/chat/conversations/{demo['conv']}/messages"
    res = {n: c.post(url, json={"content": "x" * n}, cookies=ck).status_code for n in (8000, 8001, 54016)}
    res["8001 with unknown name"] = c.post(url, json={"content": "Acme Corp " + "x" * 8000}, cookies=ck).status_code
    record("R07", "8001-char message is 422 before resolve", res,
           res[8000] == 200 and res[8001] == 422 and res[54016] == 422 and res["8001 with unknown name"] == 422)


def test_R09_odd_separators_are_masked():
    cases = {
        "underscores": "000_00_1234", "slashes": "000/00/1234",
        "double newline": "000\n\n00\n\n1234", "CRLF CRLF": "000\r\n\r\n00\r\n\r\n1234",
        "wide spaces": "000  -  00  -  1234",
        "zero-width between groups": "000\u200b00\u200b1234",
        "zero-width inside group": "00\u200b0-00-1234",
        "EIN underscores": "98_0004321", "EIN slashes": "98/0004321",
        "date (should NOT mask)": "2026-11-20",
        "dollar (should NOT mask)": "$1,234,567",
        "phone (should NOT mask)": "555-123-4567",
    }
    out = {k: mask_ids(v) for k, v in cases.items()}
    leaks = [k for k in cases if k.startswith(("date", "dollar", "phone")) is False
             and "***" not in out[k] and "**-" not in out[k]]
    untouched = all(out[k] == cases[k] for k in cases if k.startswith(("date", "dollar", "phone")))
    record("R09", "SF6: underscores, slashes, CRLF, zero-width masked; dates/dollars/phones not",
           {"masked": {k: out[k] for k in out if not k.startswith(("date", "dollar", "phone"))},
            "untouched": {k: out[k] for k in out if k.startswith(("date", "dollar", "phone"))},
            "leaks": leaks},
           not leaks and untouched)


def test_R10_admin_delete_cleanup_is_in_source():
    src = (Path(__file__).resolve().parents[1] / "routers" / "admin.py").read_text()
    ok = "ClientManifest" in src and "delete" in src.lower()
    record("R10", "admin delete_user removes ClientManifest rows (source check; live delete is pre-existing N10)",
           {"mentions_ClientManifest": "ClientManifest" in src}, ok)


def test_R11_manifest_nits_recorded_not_gated(demo):
    c, ck, col = demo["client"], {"session_token": demo["token"]}, demo["col"]

    def put(b):
        return c.put(f"/api/documents/collections/{col}/clients", json=b, cookies=ck).status_code
    out = {
        "documents name not uploaded": put({"clients": [{"name": "X", "documents": ["nope.txt"]}]}),
        "parent_household unknown id": put({"clients": [{"id": "a", "name": "A", "parent_household": "ghost"}]}),
    }
    # unknown parent is already 422; unknown document names are a documented nit (N4), recorded only
    record("R11", "manifest validation (N4 nits recorded; unknown parent already 422)", out,
           out["parent_household unknown id"] == 422)
