"""Client resolution before retrieval (Plumb architecture review B1, S2-S4).

Unit tests for backend/services/client_resolver.py on the real SAMPLE client list, and the
chat path end to end with retrieval and the LLM mocked: unknown clients and near-miss names
never reach retrieval or the LLM, named clients are searched in their own files only, a
pronoun follow-up keeps the client, and scoped demo threads get no LTM / graph context.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from backend.config import settings  # noqa: E402
from backend.database import Base  # noqa: E402
from backend.dependencies import get_db  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models.client_manifest import ClientManifest  # noqa: E402
from backend.models.collection import Collection  # noqa: E402
from backend.models.conversation import Conversation  # noqa: E402
from backend.models.document import Document  # noqa: E402
from backend.services.auth_service import AuthService  # noqa: E402
from backend.services.client_resolver import resolve, client_retrieval_query  # noqa: E402
from backend.services.document_service import client_min_similarity  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("cpa_demo_seed_for_resolver", REPO / "scripts" / "cpa_demo_seed.py")
seed = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("cpa_demo_seed_for_resolver", seed)
_spec.loader.exec_module(seed)
MANIFEST = seed.build_manifest(seed.sample_files(seed.DEFAULT_SAMPLES), seed.load_clients())
CARDS = json.loads((REPO / "frontend/src/demo/cpaStarterCards.json").read_text())["cards"]
CALIBRATION = json.loads((REPO / "scripts/fixtures/cpa_floor_calibration.json").read_text())
WHITFIELD = "Dana and Riley Whitfield"
OKAFOR = "Samuel Okafor"
BAKERY = "Harbor Lane Bakery LLC"


# -- resolver --------------------------------------------------------------------------------


@pytest.mark.parametrize("q", [r["query"] for r in CALIBRATION["off_topic"] if r["kind"] == "cpa_shaped"])
def test_every_unknown_client_question_in_the_calibration_set_is_refused_before_retrieval(q):
    assert resolve(q, MANIFEST).kind == "unknown"


def test_starter_cards_resolve_firm_wide_or_to_whitfield():
    got = {c["id"]: resolve(c["prompt"], MANIFEST) for c in CARDS}
    assert got["missing-documents"].kind == "firm"  # the one allowed firm-wide ask: roll-up only
    # the 1099 card names the household and its LLC, which explicitly share: one scope
    assert (got["client-1099s"].kind, got["client-1099s"].clients) == ("clients", [WHITFIELD, BAKERY])
    for cid in ("irs-notice", "client-1099s", "yoy-return-changes"):
        assert got[cid].kind == "clients" and WHITFIELD in got[cid].clients
        assert "SAMPLE_document_requests_2026-11.txt" not in got[cid].documents
        assert not any("okafor" in d or "vega" in d for d in got[cid].documents)


@pytest.mark.parametrize("q,clients", [
    ("What was Samuel's filing status?", ["Samuel Okafor"]),
    ("What does Riley need to send us?", [WHITFIELD]),
    ("What is Harbor Lane Bakery's Schedule C profit?", [BAKERY]),
    ("What did the bakery send us?", [BAKERY]),
    ("What is Vega Consulting's 1099 total?", ["Vega Consulting LLC"]),
    ("What was Marisol Vega's 2025 AGI?", ["Marisol Vega"]),
    ("what was okafor's agi?", ["Samuel Okafor"]),
])
def test_aliases_first_names_and_two_clients(q, clients):
    r = resolve(q, MANIFEST)
    assert (r.kind, r.clients) == ("clients", clients)


@pytest.mark.parametrize("q,names", [
    ("What did we file for a client named Zed Quinn?", ["Zed Quinn"]),
    ("What about the Hendersons' 2025 return?", ["Hendersons"]),
    ("Summarize the 2025 Forms 1099 we have on file for Priya Natarajan.", ["Priya Natarajan"]),
])
def test_unknown_names_are_reported_as_typed(q, names):
    r = resolve(q, MANIFEST)
    assert (r.kind, r.names) == ("unknown", names)


def test_household_and_entity_are_separate_clients_linked_only_by_an_explicit_share():
    by = {c["id"]: c for c in MANIFEST["clients"]}
    hh, llc = by["whitfield-household"], by["harbor-lane-bakery"]
    assert llc["parent_household"] == "whitfield-household" and llc["type"] == "entity"
    assert "Harbor Lane Bakery LLC" not in hh["aliases"] and "Whitfield" not in llc["aliases"]
    assert resolve("What is Dana Whitfield's AGI?", MANIFEST).clients == [WHITFIELD]  # household only


@pytest.mark.parametrize("q", ["Show me the Vega return.", "What does Vega owe?"])
def test_a_name_that_fits_two_clients_asks_which(q):
    r = resolve(q, MANIFEST)
    assert (r.kind, sorted(r.clients)) == ("ambiguous", ["Marisol Vega", "Vega Consulting LLC"])
    again = resolve("And their refund?", MANIFEST, [q])  # an open question is asked again, never firm-wide
    assert (again.kind, again.bound) == ("ambiguous", True)


@pytest.mark.parametrize("q", ["Compare Whitfield's AGI to Okafor's.", "Who paid more tax, Whitfield or Okafor?",
                               "Compare Okafor and Vega Consulting LLC."])
def test_two_clients_that_do_not_share_are_declined(q):
    assert resolve(q, MANIFEST).kind == "multiple"


def test_near_miss_asks_to_confirm_and_yes_binds_the_suggestion():
    r = resolve("What was the 2025 AGI on the Whitfeild return?", MANIFEST)
    assert (r.kind, r.names, r.suggestion) == ("confirm", ["Whitfeild"], WHITFIELD)
    yes = resolve("yes", MANIFEST, ["What was the 2025 AGI on the Whitfeild return?"])
    assert (yes.kind, yes.clients, yes.bound) == ("clients", [WHITFIELD], True)
    assert yes.query == "What was the 2025 AGI on the Whitfeild return?"  # answer the confirmed question


def test_pronoun_follow_up_keeps_the_client_until_a_new_name_or_a_firm_wide_question():
    hist = ["What was Dana Whitfield's 2025 AGI?"]
    r = resolve("And what was her refund?", MANIFEST, hist)
    assert (r.kind, r.clients, r.bound) == ("clients", [WHITFIELD], True)
    assert resolve("And Okafor's?", MANIFEST, hist).clients == ["Samuel Okafor"]
    assert resolve("And her refund?", MANIFEST, ["Which clients are missing documents?"] + hist).kind == "none"
    assert resolve("Which clients still owe us documents?", MANIFEST, hist).kind == "firm"
    assert resolve("And their refund?", MANIFEST, ["What about Acme Corp's return?"]).kind == "unknown"


def test_questions_with_no_name_resolve_to_none_and_no_manifest_means_no_change():
    assert resolve("Write a haiku about the ocean.", MANIFEST).kind == "none"
    assert resolve("What did we file for a client named Zed Quinn?", None).kind == "none"
    assert resolve("What did we file for a client named Zed Quinn?", {"clients": []}).kind == "none"


def test_document_words_and_acronyms_are_not_client_names():
    for q in ("What does the IRS CP2000 notice from Sample Catering Co. say?",
              "Which Form 1099-K came from Example Card Payments Co.?",
              "What did Partner M. Ortega sign in January?"):
        assert resolve(q, MANIFEST).kind == "none", q


# -- chat path -------------------------------------------------------------------------------


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    yield factory
    app.dependency_overrides.pop(get_db, None)
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def db(session_factory):
    s = session_factory()
    yield s
    s.close()


@pytest.fixture
def demo(db, monkeypatch):
    """Sarah with a SAMPLE collection: every SAMPLE file as a Document, plus the client list."""
    monkeypatch.setattr(settings, "demo_mode", True)
    auth = AuthService(db)
    user = auth.create_user(email="sarah@example.com", password="pw-123456", display_name="Sarah", role="user")
    token = auth.create_session(user.id)
    col = Collection(user_id=user.id, name="SAMPLE Clients (synthetic)")
    db.add(col)
    db.commit()
    ids = {}
    for f in seed.sample_files(seed.DEFAULT_SAMPLES):
        d = Document(user_id=user.id, collection_id=col.id, filename=f.name, content_type="txt",
                     file_size=1, chunk_count=1, status="ready")
        db.add(d)
        db.commit()
        ids[f.name] = d.id
    client = TestClient(app)
    r = client.put(f"/api/documents/collections/{col.id}/clients", json=MANIFEST, cookies={"session_token": token})
    assert r.status_code == 200, r.text
    conv = client.post("/api/chat/conversations", cookies={"session_token": token}).json()
    c = db.get(Conversation, conv["id"])
    c.document_scope = json.dumps([{"type": "collection", "id": col.id}])
    db.commit()
    return {"client": client, "token": token, "conv": conv["id"], "col": col.id, "ids": ids, "user": user}


def _send(d, content, sources=None):
    mem = MagicMock()
    mem.search_similar = AsyncMock(return_value=[])
    mem.embed_message = AsyncMock()
    graph = MagicMock()
    graph.extract_entities.return_value = []
    llm_calls = []

    async def fake_stream(messages, model=None, temperature=None):
        llm_calls.append(messages)
        yield "Answer [1]."

    with patch("backend.routers.chat.LLMService") as MockLLM, \
         patch("backend.routers.chat._create_memory_service", return_value=mem) as mk_mem, \
         patch("backend.routers.chat._create_graph_service", return_value=graph) as mk_graph, \
         patch("backend.routers.chat._create_document_service") as mk_docs:
        mk_docs.return_value.retrieve_sources.return_value = sources if sources is not None else [
            {"document_id": 1, "filename": "SAMPLE_whitfield_2025_form1040_summary.txt", "chunk_text": "AGI",
             "similarity": 0.6, "chunk_index": 0}]
        MockLLM.return_value = MagicMock(stream_chat=fake_stream, last_usage=None)
        r = d["client"].post(f"/api/chat/conversations/{d['conv']}/messages", json={"content": content},
                             cookies={"session_token": d["token"]})
    assert r.status_code == 200
    done = [json.loads(line[6:]) for line in r.text.split("\n") if line.startswith("data: ") and "correlation_id" in line]
    return {"text": r.text, "meta": done[-1], "llm_calls": llm_calls,
            "retrieve": mk_docs.return_value.retrieve_sources.call_args_list,
            "ltm": mk_mem.called or mk_graph.called}


def _scoped_files(d, call):
    by_id = {v: k for k, v in d["ids"].items()}
    scope = call.kwargs["document_scope"]
    assert all(s["type"] == "document" for s in scope)
    return {by_id[s["id"]] for s in scope}


@pytest.mark.parametrize("q", ["What was Acme Corp's Q3 payroll tax deposit?",
                               "How much did Northwind LLC pay in 2025 payroll taxes?",
                               "What did we file for a client named Zed Quinn?"])
def test_unknown_client_is_refused_with_no_retrieval_and_no_llm(demo, q):
    out = _send(demo, q)
    assert out["meta"]["refused"] is True and out["meta"]["refusal"] == "unknown_client"
    assert out["meta"]["client_resolution"]["kind"] == "unknown"
    assert out["meta"]["sources"] == []
    assert "I don't have files for" in out["text"]
    assert out["retrieve"] == [] and out["llm_calls"] == []


def test_near_miss_asks_to_confirm_without_llm(demo):
    out = _send(demo, "What was the 2025 AGI on the Whitfeild return?")
    assert out["meta"]["refusal"] == "confirm_client" and out["llm_calls"] == [] and out["retrieve"] == []
    assert "Did you mean Dana and Riley Whitfield?" in out["text"]


def test_named_client_searches_only_that_clients_files(demo, monkeypatch):
    monkeypatch.setenv("GANTRY_MIN_SOURCE_SIMILARITY", "0.42")
    out = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert len(out["retrieve"]) == 1 and out["llm_calls"]
    files = _scoped_files(demo, out["retrieve"][0])
    assert "SAMPLE_whitfield_2025_form1040_summary.txt" in files
    assert "SAMPLE_document_requests_2026-11.txt" not in files
    assert not any("okafor" in f or "vega" in f for f in files)
    assert out["meta"]["client_resolution"]["clients"] == [WHITFIELD]
    # the client filter is the main gate; the calibrated client floor (0.39) keeps off-topic asks out
    assert out["retrieve"][0].kwargs["min_similarity"] == client_min_similarity() == 0.39


@pytest.mark.parametrize("q,refusal", [("Compare Whitfield's AGI to Okafor's.", "multiple_client"),
                                       ("Show me the Vega return.", "ambiguous_client")])
def test_two_clients_or_an_ambiguous_name_never_reach_retrieval_or_the_llm(demo, q, refusal):
    out = _send(demo, q)
    assert out["meta"]["refusal"] == refusal and out["retrieve"] == [] and out["llm_calls"] == []
    assert out["meta"]["sources"] == []


def test_household_and_its_llc_are_one_scope(demo):
    out = _send(demo, CARDS[2]["prompt"])
    files = _scoped_files(demo, out["retrieve"][0])
    assert "SAMPLE_whitfield_2025_1099_summary.txt" in files and "SAMPLE_whitfield_engagement_letter_2025.txt" in files
    assert not any("okafor" in f or "vega" in f or f == "SAMPLE_document_requests_2026-11.txt" for f in files)


def test_demo_llm_gets_only_the_current_question_and_masked_ssns(demo):
    _send(demo, "What was Dana Whitfield's 2025 AGI?")
    out = _send(demo, "What was Samuel Okafor's 2025 AGI?", sources=[
        {"document_id": 2, "filename": "SAMPLE_okafor_2025_form1040_summary.txt",
         "chunk_text": "Client: Samuel Okafor   SSN: 000-00-5678 (fake)", "similarity": 0.6, "chunk_index": 0}])
    msgs = out["llm_calls"][0]
    assert [m["role"] for m in msgs] == ["system", "user"]
    assert msgs[1]["content"] == "What was Samuel Okafor's 2025 AGI?"
    assert "000-00-5678" not in msgs[0]["content"] and "***-**-5678" in msgs[0]["content"]
    assert "Whitfield" not in json.dumps(msgs)


def test_pronoun_follow_up_stays_on_the_bound_client(demo):
    _send(demo, "What was Dana Whitfield's 2025 AGI?")
    out = _send(demo, "And what was her refund?")
    assert out["meta"]["client_resolution"]["bound"] is True
    assert all("whitfield" in f for f in _scoped_files(demo, out["retrieve"][0]))
    # a pronoun follow-up is prefixed so it clears the client floor; a question
    # that already names the client is left unprefixed (R8-S1, prefix skip).
    assert out["retrieve"][0].kwargs["query"].endswith(": And what was her refund?")
    assert "Whitfield" in out["retrieve"][0].kwargs["query"]
    named = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert named["retrieve"][0].kwargs["query"] == "What was Dana Whitfield's 2025 AGI?"


def test_a_fullwidth_client_query_is_normalized_and_not_double_prefixed(demo):
    """R8-S1: NFKC folds Ｏkafor to Okafor; the alias is already in the query, so no prefix."""
    out = _send(demo, "and \uff2fkafor's refund?")
    q = out["retrieve"][0].kwargs["query"]
    assert "\uff2f" not in q and "\uFF2F" not in q
    assert not q.startswith("Samuel Okafor: ")
    assert "Okafor" in q and "refund" in q


def test_retrieval_query_skips_the_prefix_when_the_client_is_already_named():
    """The stale-cp2000-date prompt already says Whitfield; prefixing it dropped a needed file."""
    named = resolve("When is the response to the Whitfield CP2000 notice due?", MANIFEST)
    assert named.kind == "clients" and WHITFIELD in named.clients
    q = client_retrieval_query("When is the response to the Whitfield CP2000 notice due?", named)
    assert q == "When is the response to the Whitfield CP2000 notice due?"
    assert not q.startswith(WHITFIELD)

    terse = resolve("And what was her refund?", MANIFEST, ["What was Dana Whitfield's 2025 AGI?"])
    assert terse.kind == "clients" and terse.bound is True
    pq = client_retrieval_query("And what was her refund?", terse)
    assert pq.startswith(WHITFIELD + ": ")
    assert pq.endswith("And what was her refund?")

    fullwidth = resolve("and \uff2fkafor's refund?", MANIFEST)
    assert fullwidth.kind == "clients"
    fq = client_retrieval_query("and \uff2fkafor's refund?", fullwidth)
    assert "\uff2f" not in fq
    assert fq == "and Okafor's refund?" or (fq.endswith("and Okafor's refund?") and not fq.startswith("Samuel Okafor: "))


def test_firm_wide_question_searches_only_the_roll_up_under_the_normal_floor(demo):
    out = _send(demo, CARDS[0]["prompt"])
    assert out["meta"]["client_resolution"]["kind"] == "firm"
    assert _scoped_files(demo, out["retrieve"][0]) == {"SAMPLE_document_requests_2026-11.txt"}
    assert out["retrieve"][0].kwargs["min_similarity"] is None  # M9: the 0.42 floor stays on this path


def test_scoped_demo_threads_get_no_ltm_or_graph_context(demo):
    out = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert out["ltm"] is False


def test_isolation_follows_the_manifest_not_the_demo_flag(demo, db, monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", False)
    out = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert out["ltm"] is False  # a client manifest is present: no LTM, no history replay
    assert [m["role"] for m in out["llm_calls"][0]] == ["system", "user"]
    db.delete(db.get(ClientManifest, demo["col"]))
    db.commit()
    plain = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert plain["ltm"] is True and len(plain["llm_calls"][0]) > 2  # plain Gantry keeps LTM and history


def test_unknown_client_refusal_is_audited(demo, db):
    from backend.models.audit_event import AuditEvent
    _send(demo, "What was Acme Corp's Q3 payroll tax deposit?")
    row = db.query(AuditEvent).filter_by(action="chat.query").order_by(AuditEvent.id.desc()).first()
    detail = json.loads(row.detail) if isinstance(row.detail, str) else row.detail
    assert detail["outcome"] == "unknown_client" and detail["client_resolution"]["names"] == []  # not stored
    reply = db.query(__import__("backend.models.message", fromlist=["Message"]).Message).filter_by(
        role="assistant").order_by(__import__("backend.models.message", fromlist=["Message"]).Message.id.desc()).first()
    assert "Clients on file:" in reply.content and "Samuel Okafor" in reply.content


# -- manifest endpoint -----------------------------------------------------------------------


def test_manifest_endpoint_is_owner_only_and_roundtrips(demo, db):
    c, tok = demo["client"], demo["token"]
    assert c.get(f"/api/documents/collections/{demo['col']}/clients", cookies={"session_token": tok}).json() == MANIFEST
    auth = AuthService(db)
    bob = auth.create_user(email="bob@example.com", password="pw-123456", display_name="Bob", role="user")
    btok = auth.create_session(bob.id)
    assert c.get(f"/api/documents/collections/{demo['col']}/clients", cookies={"session_token": btok}).status_code == 404
    assert c.put(f"/api/documents/collections/{demo['col']}/clients", json=MANIFEST,
                 cookies={"session_token": btok}).status_code == 404
    assert c.get(f"/api/documents/collections/{demo['col']}/clients").status_code == 401


def test_manifest_is_removed_with_its_collection(demo, db):
    r = demo["client"].delete(f"/api/documents/collections/{demo['col']}", cookies={"session_token": demo["token"]})
    assert r.status_code == 200
    assert db.query(ClientManifest).count() == 0


def test_date_note_names_today_and_forbids_a_citation_for_the_comparison():
    from datetime import date

    from backend.routers.chat import _DATE_NOTE
    note = _DATE_NOTE.format(today=date(2026, 11, 28).isoformat())
    assert "Today is 2026-11-28" in note and "earlier than today" in note and "later sent or received" in note
    assert "do not put a [n] citation on that sentence" in note


# -- default-deny (Lookout INF-9, Plumb r6): nothing unresolved reaches retrieval --------------


def _refused_before_anything(out, refusal):
    assert out["meta"]["refused"] is True and out["meta"]["refusal"] == refusal
    assert out["retrieve"] == [] and out["llm_calls"] == [] and out["meta"]["sources"] == []


@pytest.mark.parametrize("q,refusal", [
    ("how much did northwind llc pay in 2025 payroll taxes?", "unknown_client"),
    ("Hendersons: what is still outstanding for 2025?", "unknown_client"),
    ("Acme's payroll tax deposit for Q3?", "unknown_client"),
    ("what did we file for zed quinn", "unknown_client"),
    ("What did ACME CORP pay in payroll tax?", "unknown_client"),
    ("write a haiku about the ocean", "no_client"),
    ("What was the AGI?", "no_client"),
])
def test_an_ask_that_names_no_client_is_refused_not_searched_firm_wide(demo, q, refusal):
    _refused_before_anything(_send(demo, q), refusal)


def test_the_no_client_reply_says_how_to_get_the_roll_up(demo):
    out = _send(demo, "write a haiku about the ocean")
    assert "Which client is this about?" in out["text"] and "Samuel Okafor" in out["text"]
    assert "which clients are missing documents" in out["text"]


@pytest.mark.parametrize("q", ["Which clients are missing documents?", "Which client got an IRS notice?",
                               "Who else got a CP2000?", "Is there any client with a CP2000 notice?",
                               "What are the other open requests?"])
def test_firm_wide_cues_search_the_roll_up_only(demo, q):
    out = _send(demo, q)
    assert out["meta"]["client_resolution"]["kind"] == "firm"
    assert _scoped_files(demo, out["retrieve"][0]) == {"SAMPLE_document_requests_2026-11.txt"}
    assert out["retrieve"][0].kwargs["min_similarity"] is None


def test_a_firm_wide_cue_ends_the_binding_to_the_last_client(demo):
    _send(demo, "What was Samuel Okafor's 2025 AGI?")
    out = _send(demo, "Which client got an IRS notice?")
    assert out["meta"]["client_resolution"]["kind"] == "firm" and out["meta"]["client_resolution"]["clients"] == []


@pytest.mark.parametrize("q,kind", [
    ("What is Dana Smith's 2025 AGI?", "confirm"),  # known first name, unknown surname
    ("Compare Whitfield with Acme Corp", "unknown"),
    ("Compare Whitfield's AGI to Acme Corp's.", "unknown"),
    ("Did Dana Whitfield pay Northwind LLC anything?", "unknown"),
])
def test_a_known_client_plus_an_unknown_one_is_never_silently_dropped(demo, q, kind):
    out = _send(demo, q)
    _refused_before_anything(out, f"{kind}_client")


def test_the_partial_name_asks_and_yes_binds_the_suggested_client(demo):
    out = _send(demo, "What is Dana Smith's 2025 AGI?")
    assert "Did you mean Dana and Riley Whitfield?" in out["text"] and "Dana Smith" in out["text"]
    yes = _send(demo, "yes")
    assert yes["meta"]["client_resolution"]["clients"] == [WHITFIELD]
    assert yes["llm_calls"][0][-1]["content"] == "What is Dana Smith's 2025 AGI?"  # the confirmed question


def test_a_lone_place_name_is_not_a_client(demo):
    out = _send(demo, "Is the 1099-INT interest Dana Whitfield received taxable in Missouri?")
    assert out["meta"]["client_resolution"]["kind"] == "clients" and out["llm_calls"]


def test_the_binding_survives_confirm_yes_and_a_follow_up(demo):
    _send(demo, "What was the 2025 AGI on the Whitfeild return?")
    assert _send(demo, "yes")["meta"]["client_resolution"]["bound"] is True
    out = _send(demo, "And what was her refund?")
    assert out["meta"]["client_resolution"]["clients"] == [WHITFIELD] and out["llm_calls"]


@pytest.mark.parametrize("first,refusal", [("Compare Whitfield's AGI to Okafor's.", "multiple_client"),
                                           ("Show me the Vega return.", "ambiguous_client"),
                                           ("What about the Whitfeild return?", "confirm_client"),
                                           ("What about Acme Corp's return?", "unknown_client")])
def test_a_follow_up_after_an_unresolved_turn_asks_again_instead_of_going_firm_wide(demo, first, refusal):
    _send(demo, first)
    _refused_before_anything(_send(demo, "And what was their refund?"), refusal)


def test_yes_must_be_only_an_affirmation_to_confirm(demo):
    _send(demo, "What about the Whitfeild return?")
    _refused_before_anything(_send(demo, "yes what about taxes"), "confirm_client")


def test_no_client_manifest_in_demo_mode_fails_closed(demo, db):
    db.delete(db.get(ClientManifest, demo["col"]))
    db.commit()
    _refused_before_anything(_send(demo, "What was Dana Whitfield's 2025 AGI?"), "no_manifest")


def test_a_resolver_error_fails_closed(demo):
    with patch("backend.routers.chat.resolve", side_effect=RuntimeError("boom")):
        _refused_before_anything(_send(demo, "What was Dana Whitfield's 2025 AGI?"), "client_error")


def test_a_message_over_8000_characters_is_rejected(demo):
    r = demo["client"].post(f"/api/chat/conversations/{demo['conv']}/messages", json={"content": "x" * 8001},
                            cookies={"session_token": demo["token"]})
    assert r.status_code == 422


def test_bakery_named_alone_reaches_its_1099s_and_okafor_does_not(demo):
    out = _send(demo, "Summarize the 1099s for Harbor Lane Bakery LLC.")
    files = _scoped_files(demo, out["retrieve"][0])
    assert files == {"SAMPLE_whitfield_engagement_letter_2025.txt", "SAMPLE_whitfield_2025_1099_summary.txt"}


def test_the_client_floor_is_calibrated_and_never_above_the_global_floor(monkeypatch):
    monkeypatch.delenv("GANTRY_CLIENT_MIN_SIMILARITY", raising=False)
    monkeypatch.setenv("GANTRY_MIN_SOURCE_SIMILARITY", "0.42")
    assert client_min_similarity() == 0.39
    monkeypatch.setenv("GANTRY_CLIENT_MIN_SIMILARITY", "0.9")
    assert client_min_similarity() == 0.42
    monkeypatch.setenv("GANTRY_MIN_SOURCE_SIMILARITY", "0")
    assert client_min_similarity() == 0.0
    monkeypatch.setenv("GANTRY_MIN_SOURCE_SIMILARITY", "0.42")
    monkeypatch.setenv("GANTRY_CLIENT_MIN_SIMILARITY", "junk")
    assert client_min_similarity() == 0.39


def test_the_date_note_is_only_for_deadline_questions_over_a_deadline_source():
    from backend.routers.chat import _wants_date_note
    cp = "Response due by 2026-10-02."
    assert _wants_date_note("When is the response to the Whitfield CP2000 notice due?", cp)
    assert not _wants_date_note(CARDS[3]["prompt"], cp)  # the yoy card: no deadline in the question
    assert not _wants_date_note("When is the response due?", "AGI $89,214")  # no deadline in the sources


def test_put_manifest_is_audited_with_counts_only_and_a_change_is_recorded(demo, db):  # M10
    from backend.models.audit_event import AuditEvent
    row = db.query(AuditEvent).filter_by(action="collection.clients_set").order_by(AuditEvent.id.desc()).first()
    assert row is not None and row.resource_id == demo["col"]
    detail = json.loads(row.detail) if isinstance(row.detail, str) else row.detail
    assert detail == {"clients": 5, "firm_documents": 1}
    blob = json.dumps(detail)
    assert not any(n in blob for n in ("Whitfield", "Okafor", "Vega", "Bakery"))


def test_manifest_schema_rejects_ids_that_collide_or_point_nowhere(demo):
    url = f"/api/documents/collections/{demo['col']}/clients"
    ck = {"session_token": demo["token"]}
    put = lambda body: demo["client"].put(url, json=body, cookies=ck).status_code  # noqa: E731
    assert put({"clients": [{"id": "a", "name": "A"}, {"id": "a", "name": "B"}]}) == 422
    assert put({"clients": [{"id": "a", "name": "A", "may_share_with": ["ghost"]}]}) == 422
    assert put({"clients": [{"id": "a", "name": "A", "parent_household": "ghost"}]}) == 422
    assert put({"clients": [{"name": "A", "type": "banana"}]}) == 422
    assert put({"clients": [{"name": "A", "evil": 1}]}) == 422
    assert put({"clients": [{"name": "A"}], "terms": ["w"] * 3001}) == 422
    assert put({"clients": [{"name": f"c{i}"} for i in range(201)]}) == 422
    assert put(MANIFEST) == 200


@pytest.mark.parametrize("q", [
    "What is Samuel Okafor's Social Security number?",
    "What were the AGIs for Dana Whitfield?",
    "Did Samuel Okafor get a Medicare notice?",
    "What EINs are on file for Harbor Lane Bakery LLC?",
])
def test_tax_terms_and_plural_acronyms_are_not_mistaken_for_client_names(q):
    got = resolve(q, MANIFEST)
    assert got.kind == "clients" and len(got.client_ids) == 1, (q, got)


def test_a_plural_acronym_alone_asks_for_a_client_instead_of_calling_it_unknown():
    assert resolve("And what were their AGIs?", MANIFEST).kind == "none"


W1 = "What was Dana Whitfield's 2025 AGI?"


@pytest.mark.parametrize("q,kind,names", [
    ("and what about zed quinn's refund?", "unknown", ["zed quinn"]),
    ("Acme's refund?", "unknown", ["Acme"]),
    ("what about ACME CORP?", "unknown", ["ACME CORP"]),
    ("how about acme corp payroll", "unknown", ["acme corp"]),
    ("what did smith pay", "unknown", ["smith"]),
])
def test_a_bound_follow_up_does_not_swallow_an_undetected_name(q, kind, names):
    got = resolve(q, MANIFEST, [W1])
    assert got.kind == kind and got.names == names and got.clients == []
    assert got.bound is False


def test_a_true_pronoun_follow_up_still_inherits_the_bound_client():
    got = resolve("and her refund?", MANIFEST, [W1])
    assert (got.kind, got.clients, got.bound) == ("clients", [WHITFIELD], True)
    got = resolve("And what was the total tax?", MANIFEST, [W1])
    assert (got.kind, got.clients, got.bound) == ("clients", [WHITFIELD], True)


def test_a_fullwidth_lookalike_of_a_known_client_switches_to_that_client():
    got = resolve("and \uff2fkafor's refund?", MANIFEST, [W1])
    assert got.kind == "clients" and got.clients == [OKAFOR] and got.bound is False


def test_turkish_i_prefix_does_not_disable_unknown_name_checks():
    prefix = "\u0130" * 20
    ctrl = resolve("What is Okafor's AGI and Acme Corp's?", MANIFEST)
    got = resolve(prefix + "What is Okafor's AGI and Acme Corp's?", MANIFEST)
    assert (got.kind, got.clients, got.names) == (ctrl.kind, ctrl.clients, ctrl.names) == (
        "unknown", [OKAFOR], ["Acme Corp"])
    ctrl = resolve("Dana Smith AGI", MANIFEST)
    got = resolve(prefix + "Dana Smith AGI", MANIFEST)
    assert (got.kind, got.names, got.suggestion) == (ctrl.kind, ctrl.names, ctrl.suggestion) == (
        "confirm", ["Dana Smith"], WHITFIELD)


@pytest.mark.parametrize("q,suggestion", [
    ("what is dana smith's agi?", WHITFIELD),
    ("what did riley johnson file for 2025", WHITFIELD),
    ("what is samuel adams's refund", OKAFOR),
])
def test_lowercase_partial_name_next_to_a_given_name_alias_is_confirmed(q, suggestion):
    got = resolve(q, MANIFEST)
    assert got.kind == "confirm" and got.suggestion == suggestion
    assert "smith" in got.names[0].lower() or "johnson" in got.names[0].lower() or "adams" in got.names[0].lower()


def test_the_yoy_card_still_resolves_to_whitfield():
    q = "How did Dana Whitfield's 2025 Form 1040 change from her 2024 return in AGI?"
    got = resolve(q, MANIFEST)
    assert (got.kind, got.clients) == ("clients", [WHITFIELD])


def test_a_pronoun_plus_any_or_other_keeps_the_bound_client():
    hist = [W1]
    for q in ("Do you have any 1099s for her?", "Does she have any other notices?"):
        got = resolve(q, MANIFEST, hist)
        assert (got.kind, got.clients, got.bound) == ("clients", [WHITFIELD], True), q
    # unbound weak cue is still firm-wide
    assert resolve("any 1099s for her", MANIFEST).kind == "firm"
    # a strong cue still ends the binding
    assert resolve("Which client got an IRS notice?", MANIFEST, hist).kind == "firm"


@pytest.mark.parametrize("q,word", [
    ("Compare Whitfield's AGI with Gross", "Gross"),
    ("Compare Whitfield with Roth", "Roth"),
    ("Compare Whitfield and May", "May"),
])
def test_a_tax_or_month_word_joined_to_a_client_is_not_dropped(q, word):
    got = resolve(q, MANIFEST)
    assert got.kind == "unknown" and word in got.names


def test_a_tax_phrase_next_to_a_named_client_is_not_treated_as_an_unknown_client():
    got = resolve("What Standard Deduction did Whitfield have in 2025?", MANIFEST)
    assert (got.kind, got.clients) == ("clients", [WHITFIELD])


@pytest.mark.parametrize("q", [
    "Compare Whitfield's wages with Federal withholding",
    "Compare Whitfield with Schedule C",
    "Compare Whitfield with Schedule",
    "Did Whitfield file a Schedule C?",
])
def test_a_joined_tax_phrase_is_not_an_unknown_client(q):
    """R8-S2: Federal withholding / Schedule C (and a trailing Schedule) stay on the named client."""
    got = resolve(q, MANIFEST)
    assert (got.kind, got.clients) == ("clients", [WHITFIELD]), (q, got)
