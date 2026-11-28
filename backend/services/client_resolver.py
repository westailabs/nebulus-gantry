"""Deterministic client resolution for scoped chat (CPA demo "Client Files").

A collection carries a client manifest (written by scripts/cpa_demo_seed.py from the SAMPLE
files it indexes). Each client has an id, a type (household / individual / entity), aliases,
its document filenames, an optional parent household and an explicit may_share_with list.
The manifest also lists the firm-wide documents (the open-requests roll-up) and the capitalized
words that occur in the documents ("terms"). Before retrieval the chat path calls resolve().
It is DEFAULT-DENY: only a resolved client, an allowed household + LLC pair, or the firm-wide
cue reaches retrieval.

  clients    exactly one client is named (or several that explicitly share with each other, e.g.
             a household and its own LLC), or nobody is named and an earlier turn named one
             (pronoun follow-up): retrieve only those clients' documents.
  firm       a firm-wide cue ("which clients", "who else", "any", ...) and no client named:
             retrieve only the manifest's firm-wide documents (the roll-up), never client files.
  unknown    a capitalized name that is no client, or a known client plus an unknown one in the
             same ask: "I don't have files for X", no retrieval, no LLM call.
  ambiguous  one mention fits several clients ("the Vega return"): ask which. No LLM call.
  confirm    a near-miss ("Whitfeild") or a known first name with an unknown surname
             ("Dana Smith"): ask to confirm. No LLM call.
  multiple   two clients that do not share were named: decline to mix them. No LLM call.
  none       no client named, nothing bound, no firm-wide cue: ask which client. No LLM call.

An unresolved turn is carried by the thread: after confirm / ambiguous / multiple / unknown,
a follow-up that names nobody gets the same question again; after "yes" to a confirm the
suggested client stays bound. The binding is recomputed from the stored user turns, so it
needs no extra column. No client names live in code: every client word comes from the manifest.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace

from backend.services.keyword_boost import _STOPWORDS

_WORD = re.compile(r"[^\W_][\w&'\u2019-]*", re.UNICODE)
_SENTENCE_START = re.compile(r"(^|[.?!:;]\s*)$")
# Month names and tax-word surnames: a leftover joined to a known client is unknown
# ("with Gross", "and May"). Other _NOT_NAMES words that start a tax phrase
# ("Federal withholding", "Schedule C") are not treated as surnames (R8-S2).
_SURNAME_COLLISIONS = frozenset(
    "gross roth january february march april may june july august "
    "september october november december".split()
)
# Extra tax-phrase words not already in _CHAT_WORDS / _NOT_NAMES, used so a leftover
# "Standard Deduction" is not treated as a two-word unknown name (Lookout N1c).
_TAX_PHRASE_WORDS = frozenset(
    "standard internal revenue service basis savings account direct deposit "
    "investment capital gains gain cost health net self employment "
    "depreciation amortization".split()
)
# Capitalized words that are never a client name on their own.
_NOT_NAMES = frozenset(
    "i ok okay yes no please thanks hi hello january february march april may june july august "
    "september october november december monday tuesday wednesday thursday friday saturday sunday "
    # tax and document words that start a capitalized phrase mid-question ("Okafor's Social Security number")
    "social security medicare medicaid schedule form notice letter return filing federal state estimated "
    "engagement adjusted gross income qualified business roth traditional quarter tax taxable refund".split()
)
_PLURAL_ACRONYM = re.compile(r"^[A-Z0-9][A-Z0-9&-]*[A-Z]s$")  # AGIs, EINs, ITINs
# Cues that a question is about the firm as a whole, not one client. They end any binding to an
# earlier client and (with no client named) select the firm-wide roll-up only.
_FIRM_CUES = frozenset({"clients", "client", "firm", "everyone", "anyone", "everybody"})
_WEAK_FIRM_CUES = frozenset({"other", "others", "any"})
_PRONOUNS = frozenset({"he", "she", "her", "hers", "his", "him", "they", "them", "their", "theirs", "it", "its"})
_WHO_ELSE = re.compile(r"\bwho else\b", re.IGNORECASE)
_YES = frozenset({"yes", "yeah", "yep", "correct", "right", "sure", "y"})
_AFFIRM = _YES | {"please", "thanks"}
_CONNECTORS = frozenset({"and", "with", "to", "vs", "versus", "or", "than", "against", "from", "between"})
_COMPANY_WORDS = frozenset({"llc", "inc", "corp", "co", "ltd", "company", "corporation", "partners", "group"})
# Short tax/business acronyms: not treated as an unknown ALL-CAPS client name.
_ACRONYMS = frozenset("agi ein itin ssn irs cpa ytd yoy llc inc ltd".split())
# A follow-up names someone else if an unknown token follows one of these.
_NAME_FRAME = re.compile(
    r"(?i)(?:[.?!:;]\s*|\b(?:about|for|did|does|do|vs|versus|than|or|with|and)\s+)$"
)
# Function and ordinary tax-chat words: not a client name on a follow-up.
_CHAT_WORDS = frozenset(
    "a an the this that these those there here it its i me my mine we us our you your "
    "he she they him her his hers theirs them their what which who whom whose where when why how "
    "is are was were be been being am do does did doing done have has had having will would could "
    "should may might must and or but if then than as of in on at to for from by with about into "
    "over after before out up so not no yes yeah yep ok okay please thanks thank hi hello also "
    "still just only already again any other others another all each every both few more most such "
    "refund refunds return returns tax taxes total totals income wage wages payment payments pay "
    "paid paying owe owed owing due amount amounts estimated confirmation confirmations deadline "
    "deadlines extension extensions notice notices letter letters email emails form forms schedule "
    "schedules document documents request requests outstanding missing filed file filing interest "
    "deduction deductions credit credits withhold withholding withheld summarize summary change "
    "changes propose proposed status year years quarterly quarter q1 q2 q3 q4 ytd yoy agi ein itin "
    "ssn irs cpa social security medicare medicaid federal state engagement adjusted gross "
    "qualified business roth traditional taxable payroll bookkeeping one two three four five six "
    "seven eight nine ten print tell say said give show list compare versus vs recipe haiku "
    "limerick capital ocean bread sourdough wifi router open received signed partner part line "
    "note reason options services sample named name names using write wrote writing explain "
    "describe review check confirm update draft prepare calculate estimate report include provide "
    "follow create make take get find look need want try help keep put set run see consider given "
    "based after before during without regarding per please can could would should will our each "
    "profit profits loss losses owner owners accountant accountants partners signature sign else got gets getting gone yet ever never already always something anything nothing everything someone anyone everyone somehow anyway however therefore paperwork paper papers exist exists existed".split()
)
TYPO_CUTOFF = 0.8
MAX_HISTORY = 10
ASK_KINDS = ("unknown", "ambiguous", "confirm", "multiple", "none")  # answered before retrieval


@dataclass
class Resolution:
    kind: str  # "clients" | "firm" | "unknown" | "ambiguous" | "confirm" | "multiple" | "none"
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
        if self.kind in ("unknown", "confirm"):
            d["names"] = []  # a prospect's or a typo'd name is not stored in the audit detail
        return d


def _cid(client: dict) -> str:
    return client.get("id") or client["name"]


def _strip_possessive(word: str) -> str:
    for suffix in ("'s", "\u2019s", "'", "\u2019"):
        if word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _normalize(text: str) -> str:
    """NFKC, drop format/control characters (zero-width, soft hyphen, bidi), collapse space.

    Mentions and name-runs then share one string and one set of offsets, so a length-changing
    case-fold (Turkish I) cannot shift a later span and skip an unknown name.
    """
    text = unicodedata.normalize("NFKC", text or "")
    kept = []
    for ch in text:
        cat = unicodedata.category(ch)
        if cat == "Cf" or (cat == "Cc" and ch not in "\t\n\r"):
            continue
        # Split at a Latin / non-Latin letter boundary so a glued prefix (Turkish I)
        # cannot hide "Dana Smith", but keep the letters so a name written in
        # another script still reaches the name detector (Lookout N1b).
        if kept and kept[-1].isalpha() and ch.isalpha() and kept[-1].isascii() != ch.isascii():
            kept.append(" ")
        kept.append(ch)
    return re.sub(r"\s+", " ", "".join(kept)).strip()


def _normalize_manifest(manifest: dict) -> dict:
    out = {**manifest, "clients": [], "terms": [_normalize(t) for t in manifest.get("terms") or []]}
    for c in manifest.get("clients") or []:
        cc = {**c, "name": _normalize(c["name"])}
        if c.get("aliases"):
            cc["aliases"] = [_normalize(a) for a in c["aliases"]]
        out["clients"].append(cc)
    return out


def _chat_vocab(terms: set[str]) -> set[str]:
    return (_CHAT_WORDS | _STOPWORDS | _NOT_NAMES | _FIRM_CUES | _WEAK_FIRM_CUES | _COMPANY_WORDS | _YES | _AFFIRM | _CONNECTORS | terms)


def _is_short_acronym(word: str) -> bool:
    core = word.replace("-", "")
    return core.lower() in _ACRONYMS or (core.isupper() and core.isalpha() and len(core) <= 3)


def _is_latin_script_letter(ch: str) -> bool:
    """ASCII letters and Latin-extended (Turkish I, accented Latin) — not CJK/Cyrillic/Arabic/Greek."""
    if not ch.isalpha():
        return False
    if ch.isascii():
        return True
    return "LATIN" in unicodedata.name(ch, "")


def _has_non_latin_name(word: str) -> bool:
    return any(ch.isalpha() and not _is_latin_script_letter(ch) for ch in word)


def _keep_undetected(text: str, start: int, parts: list[tuple[str, int, int]]) -> bool:
    """Whether a run that `_name_runs` would miss is still a name-like token."""
    first = parts[0][0]
    if any(_has_non_latin_name(w) for w, _, _ in parts):
        return True
    has_ascii = any(ch.isascii() and ch.isalpha() for ch in first)
    # A run of only Turkish I (or other non-ASCII Latin) is a glued prefix, not a name.
    if first.isupper() and not _is_short_acronym(first) and has_ascii:
        return True
    if first[:1].isupper() and has_ascii and _SENTENCE_START.search(text[:start]):
        return True
    words = [w for w, _, _ in parts]
    if len(words) >= 2 or words[-1].lower() in _COMPANY_WORDS:
        return True
    if first[:1].isupper():
        return False  # lone mid-sentence 'Missouri': leave to `_client_like`
    # The raw span is already possessive-stripped. A bare lowercase leftover
    # ("acme?", "pemberton") is handled on the carry path in `_step` (N1a).
    return bool(_NAME_FRAME.search(text[:start]))


def _undetected_name_likes(text: str, spans: list[tuple[int, int]], terms: set[str]) -> list[tuple[str, int, int]]:
    """Name-like runs `_name_runs` misses: sentence-initial, ALL-CAPS, or lowercase."""
    vocab = _chat_vocab(terms)
    runs: list[tuple[str, int, int]] = []
    current: list[tuple[str, int, int]] = []
    prev_end = None

    def flush():
        if current:
            phrase, s, e = " ".join(w for w, _, _ in current), current[0][1], current[-1][2]
            if _keep_undetected(text, s, current):
                runs.append((phrase, s, e))

    for m in _WORD.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            flush()
            current, prev_end = [], None
            continue
        word = _strip_possessive(m.group())
        low = word.lower()
        adjacent = bool(current) and prev_end is not None and not text[prev_end:m.start()].strip()
        company_tail = adjacent and low in _COMPANY_WORDS
        if (any(ch.isdigit() for ch in word) or low in vocab or _is_short_acronym(word)) and not company_tail:
            flush()
            current, prev_end = [], None
            continue
        if current and not adjacent:
            flush()
            current = []
        current.append((word, m.start(), m.start() + len(word)))
        prev_end = m.end()
    flush()
    return runs


def _surname_words(client: dict) -> set[str]:
    words = [_strip_possessive(w).lower() for w in _WORD.findall(client.get("name") or "")
             if w.lower() not in _COMPANY_WORDS]
    return {words[-1]} if words else set()


def _is_given_name_alias(token: str, client: dict) -> bool:
    """A single-token alias that is not the client's surname, e.g. 'Dana' or 'Samuel'."""
    parts = [_strip_possessive(w).lower() for w in _WORD.findall(token)]
    return len(parts) == 1 and parts[0] not in _surname_words(client)


def _adjacent_word(text: str, span: tuple[int, int], side: str) -> tuple[str, int, int] | None:
    """The word immediately before or after `span`, or None if a gap of other text sits between."""
    if side == "after":
        m = _WORD.search(text[span[1]:])
        if not m or text[span[1]: span[1] + m.start()].strip():
            return None
        return m.group(), span[1] + m.start(), span[1] + m.end()
    last = None
    for m in _WORD.finditer(text[: span[0]]):
        last = m
    if not last or text[last.end(): span[0]].strip():
        return None
    return last.group(), last.start(), last.end()


def _aliases(client: dict) -> list[str]:
    names = {client["name"], *(client.get("aliases") or [])}
    return sorted((a.strip() for a in names if a and a.strip()), key=len, reverse=True)


def _mentions(text: str, clients: list[dict]) -> list[tuple[tuple[int, int], list[dict]]]:
    """Alias mentions as (span, clients that alias fits). A mention inside a longer one is dropped,
    so "Marisol Vega" is one mention of one client even though "Vega" alone fits two."""
    found: dict[tuple[int, int], list[dict]] = {}
    for c in clients:
        for alias in _aliases(c):
            # IGNORECASE on the same string `_name_runs` uses, so offsets cannot drift.
            # (?i:alias) so IGNORECASE does not widen the ASCII lookarounds to Turkish I.
            pattern = r"(?<![A-Za-z0-9])(?i:" + re.escape(alias) + r")(?![A-Za-z0-9])"
            for m in re.finditer(pattern, text):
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


def _name_runs(text: str, spans: list[tuple[int, int]], terms: set[str]) -> list[tuple[str, int, int]]:
    """Runs of capitalized, non-sentence-initial words that are not known words: (phrase, start, end)."""
    runs: list[tuple[str, int, int]] = []
    current: list[tuple[str, int, int]] = []
    prev_end = None

    def flush():
        if current:
            runs.append((" ".join(w for w, _, _ in current), current[0][1], current[-1][2]))

    for m in _WORD.finditer(text):
        word = _strip_possessive(m.group())
        low = word.lower()
        adjacent = bool(current) and prev_end is not None and not text[prev_end:m.start()].strip()
        company_tail = adjacent and low in _COMPANY_WORDS and not any(s <= m.start() < e for s, e in spans)
        is_name = company_tail or (
            word[:1].isupper()
            and not word.isupper()
            and not _PLURAL_ACRONYM.match(word)
            and not any(ch.isdigit() for ch in word)
            and not _SENTENCE_START.search(text[: m.start()])
            and not any(s <= m.start() < e for s, e in spans)
            and low not in _STOPWORDS
            and low not in _NOT_NAMES
            and low not in terms
        )
        if is_name and adjacent:
            current.append((word, m.start(), m.start() + len(word)))
        else:
            flush()
            current = [(word, m.start(), m.start() + len(word))] if is_name else []
        prev_end = m.end() if is_name else None
    flush()
    return runs


def _gap_words(gap: str) -> list[str]:
    gap = re.sub(r"^(?:'s|\u2019s|'|\u2019)", "", gap.strip())
    return [w.lower() for w in re.findall(r"[A-Za-z&]+", gap)]


def _relation(text: str, run: tuple[str, int, int], spans: list[tuple[int, int]]) -> str | None:
    """How an unknown name run sits next to a known client mention: "adjacent" (a partial name such as
    "Dana Smith"), "joined" (a connector between them: "Whitfield with Acme"), or None."""
    _, s, e = run
    best = None
    for a, b in spans:
        gap = text[b:s] if b <= s else text[e:a] if e <= a else None
        if gap is None:
            continue
        words = _gap_words(gap)
        if not words:
            return "adjacent"
        if len(words) <= 4 and any(w in _CONNECTORS for w in words):
            best = "joined"
    return best


def _is_tax_phrase(phrase: str) -> bool:
    """Every word is a known tax/chat term or a short acronym ("Schedule C")."""
    vocab = (_CHAT_WORDS | _STOPWORDS | _NOT_NAMES | _TAX_PHRASE_WORDS | _COMPANY_WORDS | _ACRONYMS)
    words = phrase.split()
    return bool(words) and all(w.lower() in vocab or _is_short_acronym(w) for w in words)


def _client_like(run: tuple[str, int, int], relation: str | None) -> bool:
    """A leftover run next to a named client: adjacent, joined, a company word, or two words.

    The two-word rule is skipped for tax phrases ("Standard Deduction") so those stay on
    the named client (N1c). A non-Latin letter run is always a leftover name (N1b).
    """
    words = run[0].split()
    if relation is not None or words[-1].lower() in _COMPANY_WORDS:
        return True
    if _has_non_latin_name(run[0]):
        return True
    if len(words) >= 2:
        return not _is_tax_phrase(run[0])
    return False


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


def _given_name_partials(text, mentions, spans, vocab, seen):
    """Leftover tokens adjacent to a given-name-only alias ('dana smith')."""
    extra = []
    for span, fits in mentions:
        if len(fits) != 1 or not _is_given_name_alias(text[span[0]:span[1]], fits[0]):
            continue
        for tok in (_adjacent_word(text, span, "after"), _adjacent_word(text, span, "before")):
            if not tok:
                continue
            raw, s, e = tok
            word = _strip_possessive(raw)
            if (s, s + len(word)) in seen or any(a <= s < b for a, b in spans):
                continue
            low = word.lower()
            if any(ch.isdigit() for ch in word) or low in vocab or _is_short_acronym(word):
                continue
            run = (word, s, s + len(word))
            extra.append((run, "adjacent"))
            seen.add((run[1], run[2]))
    return extra


def _joined_taxword_runs(text, spans, seen):
    """A surname/month collision (Gross, Roth, May) joined to a known client by a connector.

    A lone leftover tax word that starts a phrase ("Federal withholding", "Schedule C",
    or a trailing "Schedule") is not a surname (R8-S2).
    """
    extra = []
    for m in _WORD.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            continue
        word = _strip_possessive(m.group())
        low = word.lower()
        if low not in _SURNAME_COLLISIONS or not (word[:1].isupper() and not word.isupper()):
            continue
        run = (word, m.start(), m.start() + len(word))
        if (run[1], run[2]) in seen:
            continue
        if _relation(text, run, spans) == "joined":
            extra.append((run, "joined"))
            seen.add((run[1], run[2]))
    return extra


def _resolve_mentions(text: str, mentions: list, terms: set[str]) -> Resolution:
    for span, fits in mentions:
        if len(fits) > 1:
            return Resolution("ambiguous", clients=[c["name"] for c in fits], client_ids=[_cid(c) for c in fits],
                              names=[text[span[0]:span[1]]])
    named: list[dict] = []
    for _, fits in mentions:
        if fits[0] not in named:
            named.append(fits[0])
    spans = [s for s, _ in mentions]
    extra = [(r, _relation(text, r, spans)) for r in _name_runs(text, spans, terms)]
    extra = [(r, rel) for r, rel in extra if _client_like(r, rel)]
    seen = {(r[1], r[2]) for r, _ in extra}
    for r in _undetected_name_likes(text, spans, terms):
        if (r[1], r[2]) not in seen and _client_like(r, _relation(text, r, spans)):
            extra.append((r, _relation(text, r, spans)))
            seen.add((r[1], r[2]))
    vocab = _chat_vocab(terms)
    extra.extend(_given_name_partials(text, mentions, spans, vocab, seen))
    extra.extend(_joined_taxword_runs(text, spans, seen))
    if extra:  # a known client plus a name that is not one: never drop it silently
        for r, rel in extra:
            if rel == "adjacent" and len(named) == 1:  # "Dana Smith": a partial name, confirm it
                lo = min(r[1], *(s[0] for s in spans))
                hi = max(r[2], *(s[1] for s in spans))
                return Resolution("confirm", names=[text[lo:hi]], suggestion=named[0]["name"])
        names, seen_n = [], set()
        for r, _ in extra:
            if r[0] not in seen_n:
                names.append(r[0])
                seen_n.add(r[0])
        return Resolution("unknown", clients=[c["name"] for c in named], names=names)
    if all(_share(a, b) for i, a in enumerate(named) for b in named[i + 1:]):
        return _chosen(named)
    return Resolution("multiple", clients=[c["name"] for c in named], client_ids=[_cid(c) for c in named])


def _resolve_one(text: str, manifest: dict) -> Resolution:
    clients = manifest.get("clients") or []
    terms = {t.lower() for t in manifest.get("terms") or []}
    mentions = _mentions(text, clients)
    if mentions:
        return _resolve_mentions(text, mentions, terms)
    phrases = [r[0] for r in _name_runs(text, [], terms)]
    for r in _undetected_name_likes(text, [], terms):
        if r[0] not in phrases:
            phrases.append(r[0])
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
    return {_strip_possessive(w).lower() for w in _WORD.findall(text or "")}


_FOLLOWUP_WORDS = frozenset(
    "much many very really quite well too also still even same next last first "
    "again already always never ever yet else further more most less least "
    "repeat repeats repeated repeating continue continues continued continuing "
    "number numbers figure figures rate rates info information data detail details "
    "copy copies export exported exporting download downloaded "
    "attachment attachments pdf thing things item items "
    "question questions part parts bit bits "
    "go ahead wait hold on sure okay ok please thanks "
    "total totals amount amounts owed owe due paid pay "
    "again here there now then just only also".split()
)


def _function_vocab() -> set[str]:
    """Chat, stop, tax, and ordinary continuation words. Corpus terms are excluded
    so a word like "harbor" (an alias fragment and a term) is still a leftover
    name on a follow-up (N1a)."""
    return (_CHAT_WORDS | _STOPWORDS | _NOT_NAMES | _TAX_PHRASE_WORDS | _FOLLOWUP_WORDS
            | _FIRM_CUES | _WEAK_FIRM_CUES | _COMPANY_WORDS | _YES | _AFFIRM
            | _CONNECTORS | _ACRONYMS)


def _followup_name_tokens(text: str) -> list[str]:
    vocab = _function_vocab()
    out, seen = [], set()
    for w in _WORD.findall(text or ""):
        token = _strip_possessive(w)
        low = token.lower()
        if low in vocab or any(ch.isdigit() for ch in token) or _is_short_acronym(token):
            continue
        if low not in seen:
            out.append(token)
            seen.add(low)
    return out


def _is_affirmative_followup(text: str) -> bool:
    """Carry a bound client only for a pronoun, or a continuation with no name-like token."""
    if _words(text) & _PRONOUNS:
        return True
    return not _followup_name_tokens(text)


def _step(text: str, manifest: dict, state: tuple[Resolution, str] | None) -> Resolution:
    """Resolution of one turn given the resolution of the turn before it."""
    res = _resolve_one(text, manifest)
    if res.kind != "none":
        return res
    words = _words(text)
    # Precedence: explicit name (already returned) > strong firm cues > pronoun + bound
    # client > weak cues (any/other) > unbound weak cue.
    if words & _FIRM_CUES or _WHO_ELSE.search(text):
        return Resolution("firm")
    bound_client = state is not None and state[0].kind == "clients"
    if words & _WEAK_FIRM_CUES and not (words & _PRONOUNS and bound_client):
        return Resolution("firm")
    if state is None:
        return res
    prev, prev_text = state
    if prev.kind == "confirm":
        if words and words <= _AFFIRM and words & _YES:
            out = _chosen([c for c in manifest["clients"] if c["name"] == prev.suggestion])
            out.bound, out.query = True, prev.query or prev_text
            return out
        return replace(prev, bound=True, query=prev.query or prev_text)  # still unanswered: ask again
    if prev.kind in ("clients", "unknown", "ambiguous", "multiple"):
        if prev.kind == "clients" and not _is_affirmative_followup(text):
            leftovers = _followup_name_tokens(text)
            return Resolution("unknown", names=leftovers)
        return replace(prev, bound=True, query=None)
    return res


def _query_already_names_client(query: str, client_names: list[str]) -> bool:
    """The normalized query already contains a token from a resolved client's name."""
    qwords = _words(query)
    for name in client_names:
        if not name:
            continue
        if re.search(rf"(?i)(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", query):
            return True
        for w in _WORD.findall(name):
            low = _strip_possessive(w).lower()
            if low in _STOPWORDS or low in _COMPANY_WORDS or len(low) < 3:
                continue
            if low in qwords:
                return True
    return False


def client_retrieval_query(question: str, resolution: Resolution | None) -> str:
    """NFKC the question; prefix the client name only when it is not already in the query.

    Pronoun and terse follow-ups still get the prefix so they clear the client floor;
    a question that already names the client is left unprefixed so extra name tokens
    do not push another of that client's files out of the top-k (stale-cp2000-date).
    """
    query = _normalize(question or "")
    if resolution is None or resolution.kind != "clients":
        return query
    if _query_already_names_client(query, resolution.clients):
        return query
    return f"{', '.join(resolution.clients)}: {query}"


def resolve(text: str, manifest: dict | None, history: list[str] | tuple = ()) -> Resolution:
    """Resolve the client(s) of ``text``. ``history``: earlier user turns, newest first."""
    if not manifest or not manifest.get("clients"):
        return Resolution("none")
    manifest = _normalize_manifest(manifest)
    text = _normalize(text)
    state: tuple[Resolution, str] | None = None
    res = Resolution("none")
    for turn in [*reversed([_normalize(t) for t in list(history)[:MAX_HISTORY]]), text]:
        res = _step(turn, manifest, state)
        state = (res, turn)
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
    listing = f" Clients on file: {', '.join(on_file)}." if on_file else ""
    if res.kind == "unknown":
        own = f" I can answer about {_or_list(res.clients)} on its own: ask again with just that client." \
            if res.clients else ""
        return (f"I don't have files for that client: I couldn't match {_quoted(res.names)} to a client on file, "
                f"so I won't answer from another client's documents.{own}{listing}")
    if res.kind == "ambiguous":
        return (f'"{res.names[0]}" matches more than one client: {_or_list(res.clients)}. '
                "Which one do you mean? I won't guess.")
    if res.kind == "confirm":
        return (f'I don\'t have a client named "{res.names[0]}". Did you mean {res.suggestion}? '
                f'Reply "yes" to use {res.suggestion}\'s files, or ask again with the client\'s name.')
    if res.kind == "multiple":
        return (f"I answer about one client at a time so their files never mix in one answer. "
                f"Ask about {_or_list(res.clients).replace(' or ', ' first, then ', 1)}.")
    if res.kind == "none":
        return ("Which client is this about? I answer about one client at a time, from that client's own files."
                f"{listing} For the firm-wide open requests, ask which clients are missing documents.")
    return None
