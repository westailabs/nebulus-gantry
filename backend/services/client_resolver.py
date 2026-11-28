"""Deterministic client resolution for scoped chat (CPA demo "Client Files").

A collection can carry a client manifest (written by scripts/cpa_demo_seed.py from the
SAMPLE files it indexes): each client's name, aliases and document filenames, the firm-wide
documents, and the capitalized words that occur in the documents ("terms"). Before retrieval
the chat path calls resolve() to decide which client(s) a message is about:

  clients  one or more known clients are named, or none is named and an earlier turn in the
           thread named one (pronoun follow-ups): retrieve only those clients' documents
           (the union for two or more). Firm-wide documents are left out.
  unknown  a capitalized name that is not a client, an alias or a document word, and no
           known client: answer "I don't have files for X" with no retrieval and no LLM call.
  confirm  a near-miss of a known name ("Whitfeild"): ask to confirm, no LLM call.
  none     no client named and nothing bound, or a firm-wide question ("which clients ..."):
           search everything in scope; the similarity floor stays the backstop.

No client names live in code: every client word comes from the manifest. Known limits: an
unknown name typed in lowercase ("zed quinn"), or only as the first word of a sentence, is
not detected and falls back to the floor and the grounded prompt.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import asdict, dataclass, field

from backend.services.keyword_boost import _STOPWORDS

_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9&'\u2019-]*")
_SENTENCE_START = re.compile(r"(^|[.?!:;]\s*)$")
# Capitalized words that are never a client name on their own.
_NOT_NAMES = frozenset(
    "i ok okay yes no please thanks hi hello january february march april may june july august "
    "september october november december monday tuesday wednesday thursday friday saturday sunday".split()
)
# A question about the firm as a whole is never bound to the client of an earlier turn.
_FIRM_WIDE = frozenset({"clients", "firm", "everyone", "anyone", "everybody"})
_YES = frozenset({"yes", "yeah", "yep", "correct", "right", "sure", "y", "yes,"})
TYPO_CUTOFF = 0.8
MAX_HISTORY = 10


@dataclass
class Resolution:
    kind: str  # "clients" | "unknown" | "confirm" | "none"
    clients: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)  # unknown / near-miss words as typed
    suggestion: str | None = None
    bound: bool = False

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("documents")
        return d


def _strip_possessive(word: str) -> str:
    for suffix in ("'s", "\u2019s", "'", "\u2019"):
        if word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _aliases(client: dict) -> list[str]:
    names = {client["name"], *(client.get("aliases") or [])}
    return sorted((a.strip() for a in names if a and a.strip()), key=len, reverse=True)


def _alias_hits(text: str, clients: list[dict]) -> tuple[list[dict], list[tuple[int, int]]]:
    lowered = text.lower()
    hits: list[dict] = []
    spans: list[tuple[int, int]] = []
    for c in clients:
        for alias in _aliases(c):
            pattern = r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])"
            for m in re.finditer(pattern, lowered):
                spans.append(m.span())
                if c not in hits:
                    hits.append(c)
    return hits, spans


def _name_phrases(text: str, spans: list[tuple[int, int]], terms: set[str]) -> list[str]:
    """Runs of capitalized, non-sentence-initial words that are not known words."""
    phrases: list[str] = []
    current: list[str] = []
    prev_end = None
    for m in _WORD.finditer(text):
        word = _strip_possessive(m.group())
        low = word.lower()
        is_name = (
            word[:1].isupper()
            and not word.isupper()
            and not any(ch.isdigit() for ch in word)
            and not _SENTENCE_START.search(text[: m.start()])
            and not any(s <= m.start() < e for s, e in spans)
            and low not in _STOPWORDS
            and low not in _NOT_NAMES
            and low not in terms
        )
        if is_name and current and prev_end is not None and not text[prev_end:m.start()].strip():
            current.append(word)
        else:
            if current:
                phrases.append(" ".join(current))
            current = [word] if is_name else []
        prev_end = m.end() if is_name else None
    if current:
        phrases.append(" ".join(current))
    return phrases


def _documents(clients: list[dict]) -> list[str]:
    seen: list[str] = []
    for c in clients:
        for d in c.get("documents") or []:
            if d not in seen:
                seen.append(d)
    return seen


def _resolve_one(text: str, manifest: dict) -> Resolution:
    clients = manifest.get("clients") or []
    hits, spans = _alias_hits(text, clients)
    if hits:
        return Resolution("clients", clients=[c["name"] for c in hits], documents=_documents(hits))
    terms = {t.lower() for t in manifest.get("terms") or []}
    phrases = _name_phrases(text, spans, terms)
    if not phrases:
        return Resolution("none")
    alias_words = {
        w.lower(): c for c in clients for a in _aliases(c) for w in _WORD.findall(a) if len(w) >= 4
    }
    for phrase in phrases:
        for word in phrase.split():
            close = difflib.get_close_matches(word.lower(), list(alias_words), n=1, cutoff=TYPO_CUTOFF)
            if close:
                return Resolution("confirm", names=[word], suggestion=alias_words[close[0]]["name"])
    return Resolution("unknown", names=phrases)


def _words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text or "")}


def resolve(text: str, manifest: dict | None, history: list[str] | tuple = ()) -> Resolution:
    """Resolve the client(s) of ``text``. ``history``: earlier user turns, newest first."""
    if not manifest or not manifest.get("clients"):
        return Resolution("none")
    res = _resolve_one(text, manifest)
    words = _words(text)
    if res.kind != "none" or words & _FIRM_WIDE:
        return res
    for prev in list(history)[:MAX_HISTORY]:
        if _words(prev) & _FIRM_WIDE:
            break
        p = _resolve_one(prev, manifest)
        if p.kind == "none":
            continue
        if p.kind == "confirm":
            if words & _YES and len(words) <= 4:
                chosen = [c for c in manifest["clients"] if c["name"] == p.suggestion]
                return Resolution("clients", clients=[p.suggestion], documents=_documents(chosen), bound=True)
            break
        p.bound = True
        return p
    return res


def merge_manifests(manifests: list[dict]) -> dict:
    """One manifest for a scope that covers several collections."""
    out: dict = {"clients": [], "firm_documents": [], "terms": []}
    terms: set[str] = set()
    for m in manifests:
        out["clients"].extend(m.get("clients") or [])
        out["firm_documents"].extend(m.get("firm_documents") or [])
        terms.update(m.get("terms") or [])
    out["terms"] = sorted(terms)
    return out


def unknown_client_message(names: list[str]) -> str:
    shown = ", ".join(f'"{n}"' for n in names[:3]) or "that client"
    return (
        f"I don't have files for {shown} in Client Files, so I won't answer from another "
        "client's documents. Check the client list in Client Files, or upload that client's "
        "documents first."
    )


def confirm_client_message(name: str, suggestion: str) -> str:
    return (
        f'I don\'t have a client named "{name}". Did you mean {suggestion}? '
        f'Reply "yes" to use {suggestion}\'s files, or ask again with the client\'s name.'
    )
