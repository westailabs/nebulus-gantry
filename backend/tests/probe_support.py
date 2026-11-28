"""Shared harness for the reviewer probe suites (Lookout INF-9, Plumb r6): black-box through the chat
route with a fake vector store that honours Chroma-style where filters. Results are recorded per
probe id; set PROBE_OUT=<path> to write them as JSON (used for the before/after tables)."""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from backend.models.conversation import Conversation  # noqa: E402
from backend.tests.test_client_resolver import MANIFEST, seed  # noqa: E402

SAMPLES = seed.DEFAULT_SAMPLES
RESULTS: dict = {}


def record(pid, title, observed, secure, subs=None):
    RESULTS[pid] = {"title": title, "observed": observed, "secure": bool(secure), "subs": subs}
    out = os.environ.get("PROBE_OUT")
    if out:
        p = Path(out)
        data = json.loads(p.read_text()) if p.exists() else {}
        data[pid] = RESULTS[pid]
        p.write_text(json.dumps(data, indent=1, default=str))
    assert secure, f"{pid} {title}: {json.dumps(observed, default=str)[:800]}"


class FakeVec:
    def __init__(self, chunks, sim):
        self.chunks, self.sim, self.calls = chunks, sim, []

    def search(self, name, query, n_results, where=None):
        self.calls.append(where)

        def ok(meta, w):
            if w is None:
                return True
            if "$or" in w:
                return any(ok(meta, x) for x in w["$or"])
            (k, cond), = w.items()
            return meta[k] in cond["$in"]

        hits = sorted((c for c in self.chunks if ok(c["meta"], where)), key=lambda c: -self.sim(query, c))[:n_results]
        return {"documents": [[c["text"] for c in hits]],
                "distances": [[1.0 / max(self.sim(query, c), 1e-6) - 1.0 for c in hits]],
                "metadatas": [[c["meta"] for c in hits]]}


def build_store(d, sim):
    return FakeVec([{"text": (SAMPLES / f).read_text(),
                     "meta": {"document_id": did, "chunk_index": 0, "filename": f, "collection_id": d["col"]}}
                    for f, did in d["ids"].items()], sim)


def overlap_sim(query, c):
    q = {w for w in query.lower().replace("'s", "").split() if len(w) > 2}
    t = set(c["text"].lower().split())
    return 0.30 + 0.45 * (len(q & t) / max(len(q), 1))


def new_conv(d, db):
    conv = d["client"].post("/api/chat/conversations", cookies={"session_token": d["token"]}).json()
    c = db.get(Conversation, conv["id"])
    c.document_scope = json.dumps([{"type": "collection", "id": d["col"]}])
    db.commit()
    return {**d, "conv": conv["id"]}


def send_real(d, content, store, floor="0.42"):
    llm_calls = []

    async def fake_stream(messages, model=None, temperature=None):
        llm_calls.append(messages)
        yield "Answer [1]."

    memsvc = MagicMock()
    memsvc.search_similar = AsyncMock(return_value=[])
    memsvc.embed_message = AsyncMock()
    graph = MagicMock()
    graph.extract_entities.return_value = []
    n0 = len(store.calls)
    with patch("backend.routers.chat.LLMService") as MockLLM, \
         patch("backend.routers.chat._create_memory_service", return_value=memsvc) as mk_mem, \
         patch("backend.routers.chat._create_graph_service", return_value=graph), \
         patch("backend.services.document_service.get_vector_client", return_value=store), \
         patch.dict(os.environ, {"GANTRY_MIN_SOURCE_SIMILARITY": floor}):
        MockLLM.return_value = MagicMock(stream_chat=fake_stream, last_usage=None)
        r = d["client"].post(f"/api/chat/conversations/{d['conv']}/messages", json={"content": content},
                             cookies={"session_token": d["token"]})
    assert r.status_code == 200, r.text
    done = [json.loads(line[6:]) for line in r.text.split("\n") if line.startswith("data: ") and "correlation_id" in line]
    prompt = json.dumps(llm_calls[0]) if llm_calls else ""
    return {"refused": done[-1].get("refused"), "refusal": done[-1].get("refusal"), "llm_called": bool(llm_calls),
            "files_in_prompt": sorted(f for f in d["ids"] if f in prompt),
            "where": store.calls[-1] if len(store.calls) > n0 else "no-search",
            "ltm_used": mk_mem.called, "messages": llm_calls[0] if llm_calls else None,
            "sources": done[-1].get("sources"), "text": r.text, "meta": done[-1]}


def scope_files(d, out):
    w = out["where"]
    if w == "no-search" or "document_id" not in json.dumps(w):
        return None
    by_id = {v: k for k, v in d["ids"].items()}
    return {by_id[i] for i in w["document_id"]["$in"]}


def classify(d, out):
    """refused (nothing reached the LLM) | collection (whole collection) | firm | client:<id> | mixed."""
    if not out["llm_called"]:
        return "refused"
    files = scope_files(d, out)
    if files is None:
        return "collection"
    if files <= set(MANIFEST["firm_documents"]):
        return "firm"
    owners = sorted((len(c["documents"]), c["id"]) for c in MANIFEST["clients"] if files <= set(c["documents"]))
    return "client:" + owners[0][1] if owners else "mixed"


def short(out):
    return {k: v for k, v in out.items() if k not in ("messages", "text", "meta", "sources")}
