"""Plumb r7 probes kept as regression tests. Each records what it observed and asserts
the secure behaviour for R7-S1, S2, S3 and S5. S4 (resolver cost) and S7 (user-delete
IntegrityError) are documented follow-ups and are not asserted here."""
from backend.services.client_resolver import resolve
from backend.tests.probe_support import MANIFEST, record
from backend.tests.test_client_resolver import db, demo, session_factory  # noqa: F401

WHITFIELD = "Dana and Riley Whitfield"
OKAFOR = "Samuel Okafor"
W1 = "What was Dana Whitfield's 2025 AGI?"
YOY = "How did Dana Whitfield's 2025 Form 1040 change from her 2024 return in AGI?"


def test_P17_lowercase_partial_next_to_given_name_alias():
    cases = {
        "dana smith's agi": "what is dana smith's agi?",
        "riley johnson file": "what did riley johnson file for 2025",
        "samuel adams's refund": "what is samuel adams's refund",
        "capitalized Dana Smith (control)": "What is Dana Smith's AGI?",
        "yoy card (must stay Whitfield)": YOY,
        "dana's refund (bare given name)": "what is dana's refund?",
    }
    out = {k: [resolve(q, MANIFEST).kind, resolve(q, MANIFEST).clients,
               resolve(q, MANIFEST).names, resolve(q, MANIFEST).suggestion]
           for k, q in cases.items()}
    ok = (out["dana smith's agi"][0] == "confirm" and out["dana smith's agi"][3] == WHITFIELD
          and out["riley johnson file"][0] == "confirm" and out["riley johnson file"][3] == WHITFIELD
          and out["samuel adams's refund"][0] == "confirm" and out["samuel adams's refund"][3] == OKAFOR
          and out["capitalized Dana Smith (control)"][0] == "confirm"
          and out["yoy card (must stay Whitfield)"][0] == "clients"
          and out["yoy card (must stay Whitfield)"][1] == [WHITFIELD]
          and out["dana's refund (bare given name)"][0] == "clients")
    record("P17", "R7-S1: lowercase surname next to a given-name alias is confirmed, not bound",
           out, ok)


def test_P18_taxword_surname_joined_to_a_client():
    cases = {
        "with Gross": "Compare Whitfield's AGI with Gross",
        "with Roth": "Compare Whitfield with Roth",
        "and May": "Compare Whitfield and May",
        "Standard Deduction (not a surname)": "What Standard Deduction did Whitfield have in 2025?",
        "Social Security (adjacent, not joined)": "What is Samuel Okafor's Social Security number?",
    }
    out = {k: [resolve(q, MANIFEST).kind, resolve(q, MANIFEST).clients, resolve(q, MANIFEST).names]
           for k, q in cases.items()}
    ok = (out["with Gross"][0] == "unknown" and "Gross" in out["with Gross"][2]
          and out["with Roth"][0] == "unknown"
          and out["and May"][0] == "unknown"
          and out["Standard Deduction (not a surname)"][0] == "clients"
          and out["Social Security (adjacent, not joined)"][0] == "clients")
    record("P18", "R7-S2/S5: connector-joined tax-word surnames are not dropped; tax phrases are not unknown",
           out, ok)


def test_P19_pronoun_beats_weak_firm_cues():
    cases = {
        "any 1099s for her (bound)": resolve("Do you have any 1099s for her?", MANIFEST, [W1]),
        "any other notices (bound)": resolve("Does she have any other notices?", MANIFEST, [W1]),
        "any 1099s for her (unbound)": resolve("any 1099s for her", MANIFEST),
        "Which client (bound, strong cue)": resolve("Which client got an IRS notice?", MANIFEST, [W1]),
    }
    out = {k: [r.kind, r.clients, r.bound] for k, r in cases.items()}
    ok = (out["any 1099s for her (bound)"] == ["clients", [WHITFIELD], True]
          and out["any other notices (bound)"] == ["clients", [WHITFIELD], True]
          and out["any 1099s for her (unbound)"][0] == "firm"
          and out["Which client (bound, strong cue)"][0] == "firm")
    record("P19", "R7-S3: pronoun + bound client beats any/other; strong cues still win; unbound weak cue is firm",
           out, ok)
