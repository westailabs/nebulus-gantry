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
from backend.services.client_resolver import resolve  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("cpa_demo_seed_for_resolver", REPO / "scripts" / "cpa_demo_seed.py")
seed = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("cpa_demo_seed_for_resolver", seed)
_spec.loader.exec_module(seed)
MANIFEST = seed.build_manifest(seed.sample_files(seed.DEFAULT_SAMPLES), seed.load_clients())
CARDS = json.loads((REPO / "frontend/src/demo/cpaStarterCards.json").read_text())["cards"]
CALIBRATION = json.loads((REPO / "scripts/fixtures/cpa_floor_calibration.json").read_text())
WHITFIELD = "Dana and Riley Whitfield"
BAKERY = "Harbor Lane Bakery LLC"


# -- resolver --------------------------------------------------------------------------------


@pytest.mark.parametrize("q", [r["query"] for r in CALIBRATION["off_topic"] if r["kind"] == "cpa_shaped"])
def test_every_unknown_client_question_in_the_calibration_set_is_refused_before_retrieval(q):
    assert resolve(q, MANIFEST).kind == "unknown"


def test_starter_cards_resolve_firm_wide_or_to_whitfield():
    got = {c["id"]: resolve(c["prompt"], MANIFEST) for c in CARDS}
    assert got["missing-documents"].kind == "none"  # firm-wide roll-up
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
    assert resolve("And their refund?", MANIFEST, [q]).kind == "none"  # an open question never binds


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
    assert resolve("Which clients still owe us documents?", MANIFEST, hist).kind == "none"
    assert resolve("And their refund?", MANIFEST, ["What about Acme Corp's return?"]).kind == "unknown"


def test_generic_questions_with_no_name_stay_firm_wide_and_no_manifest_means_no_change():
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


def test_named_client_searches_only_that_clients_files(demo):
    out = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert len(out["retrieve"]) == 1 and out["llm_calls"]
    files = _scoped_files(demo, out["retrieve"][0])
    assert "SAMPLE_whitfield_2025_form1040_summary.txt" in files
    assert "SAMPLE_document_requests_2026-11.txt" not in files
    assert not any("okafor" in f or "vega" in f for f in files)
    assert out["meta"]["client_resolution"]["clients"] == [WHITFIELD]
    assert out["retrieve"][0].kwargs["min_similarity"] == 0.0  # the client filter is the gate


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


def test_firm_wide_question_keeps_the_thread_scope(demo):
    out = _send(demo, CARDS[0]["prompt"])
    assert out["retrieve"][0].kwargs["document_scope"] == [{"type": "collection", "id": demo["col"]}]
    assert out["meta"]["client_resolution"]["kind"] == "none"


def test_scoped_demo_threads_get_no_ltm_or_graph_context(demo):
    out = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert out["ltm"] is False


def test_without_demo_mode_ltm_is_still_used(demo, monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", False)
    out = _send(demo, "What was Dana Whitfield's 2025 AGI?")
    assert out["ltm"] is True


def test_unknown_client_refusal_is_audited(demo, db):
    from backend.models.audit_event import AuditEvent
    _send(demo, "What was Acme Corp's Q3 payroll tax deposit?")
    row = db.query(AuditEvent).filter_by(action="chat.query").order_by(AuditEvent.id.desc()).first()
    detail = json.loads(row.detail) if isinstance(row.detail, str) else row.detail
    assert detail["outcome"] == "unknown_client" and detail["client_resolution"]["names"] == ["Acme Corp"]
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


def test_demo_date_note_names_today_and_asks_for_later_file_activity():
    from datetime import date

    from backend.routers.chat import _DATE_NOTE
    note = _DATE_NOTE.format(today=date(2026, 11, 28).isoformat())
    assert "Today is 2026-11-28" in note and "already past" in note and "received" in note
