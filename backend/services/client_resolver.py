"""Deterministic client resolution for scoped chat (CPA demo "Client Files").

A collection can carry a client manifest (written by scripts/cpa_demo_seed.py from the SAMPLE
files it indexes). Each client has an id, a type (household / individual / entity), aliases,
its document filenames, an optional parent household and an explicit may_share_with list.
The manifest also lists the firm-wide documents and the capitalized words that occur in the
documents ("terms"). Before retrieval the chat path calls resolve():

  clients    exactly one client is named (or several that explicitly share with each other,
             e.g. a household and its own LLC), or none is named and an earlier turn named
             one (pronoun follow-up): retrieve only those clients' documents.
  unknown    a capitalized name that is no client, alias or document word, and no client:
             "I don't have files for X", no retrieval, no LLM call.
  ambiguous  one mention fits several clients ("the Vega return"): ask which. No LLM call.
  confirm    a near-miss of a known name ("Whitfeild"): ask to confirm. No LLM call.
  multiple   two clients that do not share were named: decline to mix them, ask for one
             at a time. No LLM call.
  none       no client named and nothing bound, or a firm-wide question ("which clients"):
             search everything in scope; the similarity floor stays the backstop.

No client names live in code: every client word comes from the manifest. Known limits: an
unknown name typed in lowercase ("zed quinn"), or only as the first word of a sentence, is not
detected and falls back to the floor and the grounded prompt.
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
_YES = frozenset({"yes", "yeah", "yep", "correct", "right", "sure", "y"})
TYPO_CUTOFF = 0.8
MAX_HISTORY = 10
ASK_KINDS = ("unknown", "ambiguous", "confirm", "multiple")


@dataclass
class Resolution:
    kind: str  # "clients" | "unknown" | "ambiguous" | "confirm" | "multiple" | "none"
    clients: list[str] = field(default_factory=list)  # client names (ambiguous: the candidates)
    client_ids: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)  # unknown / near-miss / ambiguous words as typed
    suggestion: str | None = None
    bound: bool = False
    query: str | None = None  # the question to answer when "yes" confirms an earlier one

    def as_dict(self) -> dict:
        d = asdict(self)
        d.pop("documents")
        d.pop("query")
        return d


def _cid(client: dict) -> str:
    return client.get("id") or client["name"]


def _strip_possessive(word: str) -> str:
    for suffix in ("'s", "\u2019s", "'", "\u2019"):
        if word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _aliases(client: dict) -> list[str]:
    names = {client["name"], *(client.get("aliases") or [])}
    return sorted((a.strip() for a in names if a and a.strip()), key=len, reverse=True)


def _mentions(text: str, clients: list[dict]) -> list[tuple[tuple[int, int], list[dict]]]:
    """Alias mentions as (span, clients that alias fits). A mention inside a longer one is dropped,
    so "Marisol Vega" is one mention of one client even though "Vega" alone fits two."""
    lowered = text.lower()
    found: dict[tuple[int, int], list[dict]] = {}
    for c in clients:
        for alias in _aliases(c):
            pattern = r"(?<![a-z0-9])" + re.escape(alias.lower()) + r"(?![a-z0-9])"
            for m in re.finditer(pattern, lowered):
                found.setdefault(m.span(), [])
                if c not in found[m.span()]:
                    found[m.span()].append(c)
    spans = sorted(found, key=lambda s: (s[0], -(s[1] - s[0])))
    kept: list[tuple[tuple[int, int], list[dict]]] = []
    for s in spans:
        if any(k[0] <= s[0] and s[1] <= k[1] and k != s for k, _ in kept):
            continue
        kept.append((s, found[s]))
    return kept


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


def _share(a: dict, b: dict) -> bool:
    """Both sides list each other in may_share_with (explicit, default empty)."""
    return _cid(b) in (a.get("may_share_with") or []) and _cid(a) in (b.get("may_share_with") or [])


def _chosen(clients: list[dict]) -> Resolution:
    return Resolution("clients", clients=[c["name"] for c in clients], client_ids=[_cid(c) for c in clients],
                      documents=_documents(clients))


def _resolve_one(text: str, manifest: dict) -> Resolution:
    clients = manifest.get("clients") or []
    mentions = _mentions(text, clients)
    if mentions:
        for span, fits in mentions:
            if len(fits) > 1:
                return Resolution("ambiguous", clients=[c["name"] for c in fits], client_ids=[_cid(c) for c in fits],
                                  names=[text[span[0]:span[1]]])
        named: list[dict] = []
        for _, fits in mentions:
            if fits[0] not in named:
                named.append(fits[0])
        if all(_share(a, b) for i, a in enumerate(named) for b in named[i + 1:]):
            return _chosen(named)
        return Resolution("multiple", clients=[c["name"] for c in named], client_ids=[_cid(c) for c in named])
    terms = {t.lower() for t in manifest.get("terms") or []}
    phrases = _name_phrases(text, [], terms)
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
        if p.kind == "confirm" and words & _YES and len(words) <= 4:
            out = _chosen([c for c in manifest["clients"] if c["name"] == p.suggestion])
            out.bound, out.query = True, prev
            return out
        if p.kind in ("clients", "unknown"):
            p.bound = True
            return p
        break  # an open question (ambiguous / confirm / multiple) is never carried forward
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


def _quoted(names: list[str]) -> str:
    return ", ".join(f'"{n}"' for n in names[:3]) or "that client"


def _or_list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


def reply_for(res: Resolution, on_file: list[str]) -> str | None:
    """The fixed reply for a resolution answered before retrieval, else None."""
    if res.kind == "unknown":
        listing = f" Clients on file: {', '.join(on_file)}." if on_file else ""
        return (f"I don't have files for {_quoted(res.names)} in Client Files, so I won't answer from "
                f"another client's documents.{listing}")
    if res.kind == "ambiguous":
        return (f'"{res.names[0]}" matches more than one client: {_or_list(res.clients)}. '
                "Which one do you mean? I won't guess.")
    if res.kind == "confirm":
        return (f'I don\'t have a client named "{res.names[0]}". Did you mean {res.suggestion}? '
                f'Reply "yes" to use {res.suggestion}\'s files, or ask again with the client\'s name.')
    if res.kind == "multiple":
        return (f"I answer about one client at a time so their files never mix in one answer. "
                f"Ask about {_or_list(res.clients).replace(' or ', ' first, then ', 1)}.")
    return None
