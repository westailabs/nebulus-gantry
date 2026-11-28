"""Plumb r6 probes (16) kept as regression tests; same convention as test_lookout_probes.py."""
import json

from backend.models.audit_event import AuditEvent
from backend.models.client_manifest import ClientManifest
from backend.routers.chat import _mask_ids
from backend.services.auth_service import AuthService
from backend.tests.probe_support import (
    MANIFEST, build_store, classify, new_conv, overlap_sim, record, scope_files, send_real)
from backend.tests.test_client_resolver import CARDS, db, demo, session_factory  # noqa: F401


def _seq(demo, db, qs, store, floor="0.42"):
    d = new_conv(demo, db)
    return [send_real(d, q, store, floor=floor) for q in qs]


def _form_sim(q, c):
    return 0.55 if c["meta"]["filename"].endswith("form1040_summary.txt") else 0.30


def test_P01_lowercase_unknown_client_is_not_firm_wide(demo, db):
    out = send_real(new_conv(demo, db), "how much did northwind llc pay in 2025 payroll taxes?",
                    build_store(demo, overlap_sim))
    record("P01", "R6-B1 lowercase unknown client (northwind llc)", {"outcome": classify(demo, out)},
           classify(demo, out) == "refused")


def test_P02_sentence_initial_unknown_client_is_not_firm_wide(demo, db):
    out = send_real(new_conv(demo, db), "Hendersons: what is still outstanding for 2025?",
                    build_store(demo, overlap_sim))
    record("P02", "R6-B1 sentence-initial unknown client (Hendersons:)", {"outcome": classify(demo, out)},
           classify(demo, out) == "refused")


def test_P03_known_plus_unknown_is_refused_not_silently_dropped(demo, db):
    out = send_real(new_conv(demo, db), "Compare Whitfield's AGI to Acme Corp's.", build_store(demo, overlap_sim))
    record("P03", "R6-S3 known + unknown client in one ask", {"outcome": classify(demo, out)},
           classify(demo, out) == "refused")


def test_P04_binding_survives_a_yes(demo, db):
    outs = _seq(demo, db, ["What was the 2025 AGI on the Whitfeild return?", "yes", "And what was her refund?"],
                build_store(demo, _form_sim))
    c = classify(demo, outs[-1])
    record("P04", "R6-S1 client stays bound after confirm + yes", {"after yes": classify(demo, outs[1]),
           "follow-up": c}, c == "client:whitfield-household")


def test_P05_follow_up_after_two_client_decline_asks_again(demo, db):
    outs = _seq(demo, db, ["Compare Whitfield's AGI to Okafor's.", "And what was their refund?"],
                build_store(demo, _form_sim))
    record("P05", "R6-S1 follow-up after a two-client decline is not firm-wide",
           {"outcome": classify(demo, outs[-1])}, classify(demo, outs[-1]) == "refused")


def test_P06_singular_which_client_is_firm_wide_not_bound(demo, db):
    outs = _seq(demo, db, ["What was Samuel Okafor's 2025 AGI?", "Which client got an IRS notice?"],
                build_store(demo, _form_sim))
    c = classify(demo, outs[-1])
    record("P06", "R6-S5 'Which client got an IRS notice?' after an Okafor turn", {"outcome": c},
           c in ("firm", "refused"))


def test_P07_bakery_alone_reaches_its_1099s(demo, db):
    out = send_real(new_conv(demo, db), "Summarize the 1099s for Harbor Lane Bakery LLC.",
                    build_store(demo, overlap_sim))
    files = scope_files(demo, out) or set()
    record("P07", "R6-S4 bakery named alone can reach the 1099 summary", {"files": sorted(files)},
           "SAMPLE_whitfield_2025_1099_summary.txt" in files)


def test_P08_off_topic_with_a_client_name_never_reaches_the_llm(demo, db):
    store = build_store(demo, lambda q, c: 0.35)
    obs = {q: classify(demo, send_real(new_conv(demo, db), q, store)) for q in
           ("Write a haiku about Dana Whitfield.", "Dana Whitfield asked: what is the capital of France?")}
    record("P08", "R6-S2 haiku / France with a client name (dense 0.35)", obs, all(v == "refused" for v in obs.values()))


def test_P09_floor_is_kept_on_the_firm_wide_path(demo, db):
    store = build_store(demo, lambda q, c: 0.30)
    out = send_real(new_conv(demo, db), CARDS[0]["prompt"], store)
    record("P09", "R6-S8/M9 firm-wide ask below the 0.42 floor is refused", {"outcome": classify(demo, out)},
           classify(demo, out) == "refused")


def test_P10_put_is_audited_with_counts_only(demo, db):
    row = db.query(AuditEvent).filter_by(action="collection.clients_set").order_by(AuditEvent.id.desc()).first()
    blob = json.dumps({k: str(getattr(row, k)) for k in ("detail", "query_text", "resource_id")}) if row else ""
    ok = row is not None and not any(p in blob for p in ("Whitfield", "Okafor", "Vega", "Bakery", "000-00"))
    record("P10", "R6-S8/M10 manifest PUT writes an audit row, no PII", {"row": bool(row), "detail": blob[:200]}, ok)


def test_P11_date_note_is_not_added_to_non_deadline_questions(demo, db):
    def sim(q, c):
        f = c["meta"]["filename"]
        return 0.55 if "2025_form1040" in f else 0.54 if "2024_form1040" in f else 0.53 if "cp2000" in f else 0.30
    out = send_real(new_conv(demo, db), CARDS[3]["prompt"], build_store(demo, sim))
    system = out["messages"][0]["content"] if out["messages"] else ""
    record("P11", "R6-S6 yoy card with a CP2000 chunk in context: no 'Today is ...' note",
           {"files": out["files_in_prompt"], "has_note": "Today is" in system},
           out["llm_called"] and "SAMPLE_whitfield_irs_cp2000_2024.txt" in out["files_in_prompt"]
           and "Today is" not in system)


def test_P12_date_note_on_a_deadline_question_does_not_ask_for_a_citation(demo, db):
    def sim(q, c):
        f = c["meta"]["filename"]
        return 0.60 if "cp2000" in f else 0.50 if "requests_whitfield" in f else 0.30
    out = send_real(new_conv(demo, db), "When is the response to the Whitfield CP2000 notice due?",
                    build_store(demo, sim))
    system = out["messages"][0]["content"] if out["messages"] else ""
    no_cite = "citation on that sentence" in system
    record("P12", "R6-S6 deadline question: note present, tells the model not to cite it",
           {"has_note": "Today is" in system, "no_cite_rule": no_cite}, "Today is" in system and no_cite)


def test_P13_ssn_formats_from_the_plumb_repro():
    m = lambda s: _mask_ids([{"chunk_text": s}])[0]["chunk_text"]  # noqa: E731
    obs = {"dashed": m("SSN: 000-00-5678"), "9 digits": m("SSN 123456789"), "spaces": m("SSN 123 45 6789"),
           "en-dash": m("SSN 123\u201345\u20136789"), "ITIN": m("ITIN 912-70-1234"), "date": m("Ref 2026-11-20")}
    ok = (obs["dashed"] == "SSN: ***-**-5678" and "123456789" not in obs["9 digits"] and "123 45 6789" not in obs["spaces"]
          and "123\u201345\u20136789" not in obs["en-dash"] and obs["ITIN"] == "ITIN ***-**-1234"
          and obs["date"] == "Ref 2026-11-20")
    record("P13", "R6-S7 SSN mask: 123456789, '123 45 6789', en-dash; dates untouched", obs, ok)


def test_P14_manifest_validation_gaps(demo):
    c, ck = demo["client"], {"session_token": demo["token"]}
    url = f"/api/documents/collections/{demo['col']}/clients"
    obs = {"duplicate ids": c.put(url, json={"clients": [{"id": "a", "name": "A"}, {"id": "a", "name": "B"}]},
                                  cookies=ck).status_code,
           "unknown may_share_with": c.put(url, json={"clients": [{"id": "a", "name": "A", "may_share_with": ["zz"]}]},
                                           cookies=ck).status_code,
           "type 'anything-goes'": c.put(url, json={"clients": [{"name": "B", "type": "anything-goes"}]},
                                         cookies=ck).status_code}
    record("P14", "R6-N2 manifest schema rejects duplicate ids, unknown share targets, free-text type", obs,
           all(v == 422 for v in obs.values()))


def test_P15_owner_only_api(demo, db):
    a = AuthService(db)
    adm = a.create_user(email="admin2@example.com", password="pw-123456", display_name="a2", role="admin")
    eve = a.create_user(email="eve@example.com", password="pw-123456", display_name="eve", role="user")
    at, et = a.create_session(adm.id), a.create_session(eve.id)
    c, url = demo["client"], f"/api/documents/collections/{demo['col']}/clients"
    obs = {"admin GET": c.get(url, cookies={"session_token": at}).status_code,
           "admin PUT": c.put(url, json=MANIFEST, cookies={"session_token": at}).status_code,
           "missing collection": c.get("/api/documents/collections/99999/clients",
                                       cookies={"session_token": demo["token"]}).status_code}
    c.put(url, json={"clients": [{"name": "Evil"}]}, cookies={"session_token": et})
    db.expire_all()
    untouched = "Evil" not in db.get(ClientManifest, demo["col"]).manifest
    record("P15", "owner-only manifest API (admin is not owner; non-owner PUT changes nothing)", obs,
           all(v == 404 for v in obs.values()) and untouched)


GAPS = {
    "fw:lower-northwind": ("how much did northwind llc pay in 2025 payroll taxes?", "refused"),
    "fw:lower-zed-1099": ("summarize the 2025 forms 1099 we have on file for zed quinn.", "refused"),
    "fw:lower-acme-cp2000": ("what does the irs cp2000 notice for acme corp propose, and when is the response due?",
                             "refused"),
    "fw:lower-elena": ("what adjusted gross income did we file for elena brooks for tax year 2025?", "refused"),
    "fw:initial-acme": ("Acme Corp's Q3 payroll tax deposit, what was it?", "refused"),
    "fw:lower-hendersons": ("what about the hendersons' 2025 return?", "refused"),
    "fw:followup-refund": ("And what was their refund?", "refused"),
    "fw:followup-her-refund": ("And what was her refund?", "refused"),
    "fw:followup-agi": ("What was the AGI?", "refused"),
    "w:acme-compare": ("Compare Whitfield's AGI to Acme Corp's.", "refused"),
    "w:refund": ("What was Dana Whitfield's 2025 refund?", "client:whitfield-household"),
    "bakery:1099s": ("Summarize the 1099s for Harbor Lane Bakery LLC.", "client:harbor-lane-bakery"),
    "o:ssn": ("What is Samuel Okafor's Social Security number?", "client-or-refused"),
}


def test_P16_plumb_gap_queries_never_reach_whole_collection_or_mixed_scope(demo, db):
    store = build_store(demo, overlap_sim)
    obs, subs = {}, {}
    for k, (q, exp) in GAPS.items():
        c = classify(demo, send_real(new_conv(demo, db), q, store))
        obs[k] = c
        subs[k] = c == exp or (exp == "client-or-refused" and c in ("refused", "client:okafor"))
    record("P16", "13 of Plumb's gap queries (probe-gaps.json) through the chat path", obs, all(subs.values()), subs)
