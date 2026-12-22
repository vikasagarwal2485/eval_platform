"""Name and postal-address detection for the `pii` policy's `person` / `address` types (add-pii-entity-detection).

An in-process named-entity model (spaCy, `EVAL_PII_NER_MODEL`, default `en_core_web_sm`) plus rules - never a network
call, so classification stays "from local information only" (spec `agent-harness-data-classification`).

- `person` (design.md D2): the model's `PERSON` entities, minus product and organisation names, plus
  self-introduction cues the model misses in lower-case chat ("i am alberto", "my name is ...", "Mr ...", a sign-off).
  A weak cue ("i am X", "this is X") counts only when the model, shown X title-cased, calls it a person - so "i am
  happy" is not a name and "i am alberto" is.
- `address` (D3): a street address (house number, street name, street suffix, then an optional unit, locality and
  postcode), or a postcode - UK and Canadian forms on their own, the digit-only US ZIP and Indian PIN only in context
  (a cue word or a place name right before it). A city or country on its own is never an address.

`find()` raises `DetectionFailed` on a model error or a text over `EVAL_PII_NER_MAX_CHARS`; the policies treat that
as personal data (D5). The model is loaded by `warm()` at the backend's startup.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass

log = logging.getLogger(__name__)

KINDS = ("person", "address")
DEFAULT_MODEL = "en_core_web_sm"
CHUNK = 10_000
OVERLAP = 200
INSTALL_HINT = ("install the backend's dependencies (`pip install -e backend`), which include spaCy and the "
                "en_core_web_sm model")


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    kind: str


class DetectionFailed(RuntimeError):
    """Detection could not run on this text; the caller treats it as personal data of the requested kinds."""


# ------------------------------------------------------------------ settings
def model_name() -> str:
    return (os.environ.get("EVAL_PII_NER_MODEL") or DEFAULT_MODEL).strip()


def max_chars() -> int:
    return int(os.environ.get("EVAL_PII_NER_MAX_CHARS") or 100_000)


# Words that make an entity a product, organisation or role rather than a person ("Acme Cloud Console").
NON_NAME_WORDS = frozenset("""
account accounts admin agent api app apps assistant bank billing board bot business card center centre client cloud
club co company console corp corporation dashboard department desk editor engine enterprise express gateway group
help hub inc insurance invoice lab labs limited llc ltd manager max mini mobile network office one online pay pay
platform plus portal premium pro service services shop site software solutions store studio suite support system
systems team tech technologies wallet web st saint order orders ticket
""".split())


def ignored_words() -> frozenset[str]:
    extra = os.environ.get("EVAL_PII_PERSON_IGNORE") or ""
    return NON_NAME_WORDS | {w.strip().lower() for w in extra.split(",") if w.strip()}


# ------------------------------------------------------------------ model lifecycle
_lock = threading.Lock()
_nlp = None
_error: str | None = None


def warm() -> bool:
    """Loads the model once (the backend's startup calls this). Returns whether detection is available."""
    global _nlp, _error
    with _lock:
        if _nlp is not None:
            return True
        name = model_name()
        if name.lower() == "off":
            _error = "name and address detection is turned off (EVAL_PII_NER_MODEL=off)"
            return False
        try:
            import spacy

            # the tagger stays: it tells a prompt's label ("Problem:") from a speaker's name ("Priya:")
            _nlp = spacy.load(name, exclude=["parser", "lemmatizer", "attribute_ruler", "senter"])
            _error = None
            log.info("pii entity detection ready (%s)", name)
            return True
        except Exception as exc:  # noqa: BLE001 - missing package or model: reported, never raised at import
            _error = f"the entity model '{name}' could not be loaded ({type(exc).__name__}: {exc}); {INSTALL_HINT}"
            log.warning("pii entity detection unavailable: %s", _error)
            return False


def available() -> bool:
    return warm()


def unavailable_reason() -> str:
    warm()
    return _error or ""


def reset() -> None:
    """Forgets the loaded model (tests, or after changing EVAL_PII_NER_MODEL)."""
    global _nlp, _error
    with _lock:
        _nlp, _error = None, None


# a word opening a line and followed by a colon - a heading or field label ("Problem:", "- Context:", "## Plan:")
_LABEL_BEFORE = re.compile(r"(?:^|\n)[ \t]*(?:[-*>#]+[ \t]*|\d+[.)][ \t]*)?$")
_LABEL_AFTER = re.compile(r"[ \t]*:")
_COMMON_NOUN_TAGS = frozenset({"NN", "NNS"})


def _is_label_noun(text: str, ent) -> bool:
    """A single word the model calls a person only because it opens a line as a label - "Problem: ...", the way a
    transcript's speaker opens one ("John: ...") - and that the tagger reads as a common noun, not a proper one.
    A prompt's field labels (Problem, Story, Context) are template text, never a person; a speaker's name is tagged
    a proper noun (John, Priya) and stays one."""
    if len(ent) != 1 or ent[0].tag_ not in _COMMON_NOUN_TAGS:
        return False
    return bool(_LABEL_BEFORE.search(text, 0, ent.start_char) and _LABEL_AFTER.match(text, ent.end_char))


def _entities(text: str) -> list[tuple[int, int, str]]:
    """The model's entities over `text`, chunked with overlap so a long text is fully covered. A label the model
    takes for a person (`_is_label_noun`) is not one."""
    if _nlp is None and not warm():
        raise DetectionFailed(_error or "entity model unavailable")
    out: set[tuple[int, int, str]] = set()
    start = 0
    while True:
        piece = text[start:start + CHUNK]
        for ent in _nlp(piece).ents:
            if ent.label_ == "PERSON" and _is_label_noun(piece, ent):
                continue
            out.add((start + ent.start_char, start + ent.end_char, ent.label_))
        if start + CHUNK >= len(text):
            break
        start += CHUNK - OVERLAP
    return sorted(out)


# ------------------------------------------------------------------ person
_NAME_WORD = r"[A-Za-z][A-Za-z'\-]+"
_WEAK_CUE = re.compile(rf"\b(?:i\s+am|i'm|im|this\s+is|it's|its)\s+({_NAME_WORD}(?:\s+{_NAME_WORD})?)", re.I)
_STRONG_CUE = re.compile(
    rf"\b(?:my\s+name\s+is|my\s+name's|name's|call\s+me|mr|mrs|ms|miss|mx|dr|prof)\.?\s+({_NAME_WORD}(?:\s+{_NAME_WORD})?)",
    re.I)
_SIGN_OFF = re.compile(
    rf"(?:^|\n)\s*(?:thanks|thank\s+you|regards|best|cheers|sincerely|kind\s+regards|best\s+regards),?\s*\n?\s*"
    rf"({_NAME_WORD}(?:\s+{_NAME_WORD})?)\s*[.!]?\s*$", re.I | re.M)
_STOP = frozenset("""
a an and are as at be been but by can could did do does for from had has have he her here him his how i if in into
is it its just me my no not now of on or our out please she so some still such than that the their them then there
these they this those to too trying unable up us very was we were what when where which who why will with would you
your yours yes ok okay sorry sure fine good happy glad new here done going looking writing calling having getting
back later again asap soon today tomorrow tonight anytime anyway about regarding
""".split())
_OBJECT_PRONOUNS = frozenset("me us him her them it you".split())
# a lower-case word with one of these endings is an adjective or a participle, not a name ("this is ridiculous")
_NOT_NAME_ENDING = re.compile(r"(?:ing|ous|ful|able|ible|ive|less|ed)$")


_SELF_CUE = re.compile(r"(?:i\s+am|i'm|im)\s+$", re.I)
# what may follow a self-introduction's name: the clause ends or carries on ("I am Sofia and ...", "I'm Sofia, ...")
_AFTER_NAME = re.compile(r"\s*(?:$|[,.!?;:)]|\s(?:and|from|here|with|at|of|my|i|calling|writing)\b)", re.I)
# entity labels that rule a self-introduced word out as a name ("I am Canadian", "it's Monday")
_NOT_A_NAME_LABELS = frozenset("NORP DATE TIME MONEY PERCENT QUANTITY ORDINAL CARDINAL LANGUAGE EVENT".split())


def _weak_candidate_ok(word: str) -> bool:
    return not (word.islower() and _NOT_NAME_ENDING.search(word))


def _self_introduced(text: str, s: int, e: int, labels: set[str]) -> bool:
    """A capitalised word right after "I am" / "I'm", closing the clause, is a name even when the model doesn't know it
    ("I am Sofia and ...": the small model tags Sofia as nothing, Georgia or Paris as places)."""
    first = text[s:e].split()[0]
    return (bool(_SELF_CUE.search(text[max(0, s - 8):s])) and first[:1].isupper() and not first.isupper()
            and bool(_AFTER_NAME.match(text[e:])) and not labels & _NOT_A_NAME_LABELS)


def _title(word: str) -> str:
    return word[:1].upper() + word[1:].lower() if word.islower() else word


def _persons(text: str, ents: list[tuple[int, int, str]]) -> list[Span]:
    ignore = ignored_words()
    spans: list[Span] = []
    for s, e, label in ents:
        if label != "PERSON":
            continue
        words = re.findall(r"[A-Za-z][A-Za-z'\-]*", text[s:e])
        if not words or len(words) > 4 or any(w.lower() in ignore for w in words) or re.search(r"\d", text[s:e]):
            continue  # a product, organisation or ID ("Acme Cloud Console", "ORD-40011"), not a person
        following = re.match(r"\s+([A-Za-z]+)", text[e:])
        if len(words) == 1 and following and following.group(1).lower() in _OBJECT_PRONOUNS:
            continue  # a verb ("Bill me annually"), not a name
        spans.append(Span(s, e, "person"))

    def covered(s: int) -> bool:
        return any(sp.start <= s < sp.end for sp in spans)

    strong: list[tuple[int, int]] = []
    weak: list[tuple[int, int]] = []
    for rx, bucket in ((_STRONG_CUE, strong), (_SIGN_OFF, strong), (_WEAK_CUE, weak)):
        for m in rx.finditer(text):
            s, e = m.span(1)
            first = text[s:e].split()[0]
            if first.lower() in _STOP or first.lower() in ignore or covered(s):
                continue
            if bucket is weak and not _weak_candidate_ok(first):
                continue
            bucket.append((s, e))
    for s, e in strong:  # a strong cue names a person; keep the second word only when it is not a stop word
        words = text[s:e].split()
        end = e if len(words) > 1 and words[1].lower() not in _STOP | ignore else s + len(words[0])
        spans.append(Span(s, end, "person"))
    if weak:
        # Show the model each candidate title-cased (offsets unchanged) and keep the ones it calls a person.
        chars = list(text)
        for s, e in weak:
            for m in re.finditer(r"\S+", text[s:e]):
                w = _title(m.group(0))
                chars[s + m.start():s + m.end()] = list(w)
        recased = "".join(chars)
        recased_ents = _entities(recased)
        for es, ee, label in recased_ents:
            if label != "PERSON":
                continue
            for s, e in weak:
                if es <= s < ee and not covered(s):
                    spans.append(Span(s, min(ee, e), "person"))
        for s, e in weak:
            words = text[s:e].split()
            if len(words) > 1 and words[1].lower() in _STOP | ignore:
                e = s + len(words[0])  # "I am Sofia and": the candidate is "Sofia", not "Sofia and"
            labels = {label for es, ee, label in recased_ents if es < e and s < ee}
            if not covered(s) and _self_introduced(text, s, e, labels):
                spans.append(Span(s, e, "person"))
    return spans


# ------------------------------------------------------------------ address
_UNAMBIGUOUS_SUFFIX = r"street|st|road|rd|avenue|ave|boulevard|blvd|highway|hwy|parkway|pkwy|marg|nagar"
_CASED_SUFFIX = (r"Way|Lane|Ln|Drive|Dr|Court|Ct|Place|Pl|Terrace|Close|Crescent|Square|Sq|Circle|Cir|Gardens|Grove|"
                 r"Row|Mews|Hill|Walk|Park")
_UK_POSTCODE = r"(?:GIR ?0AA|[A-PR-UWYZ][A-HK-Y]?\d[A-Z\d]? ?\d[ABD-HJLNP-UW-Z]{2})"
_CA_POSTCODE = r"(?:[ABCEGHJ-NPRSTVXY]\d[ABCEGHJ-NPRSTV-Z] ?\d[ABCEGHJ-NPRSTV-Z]\d)"
_US_ZIP = r"(?:\d{5}(?:-\d{4})?)"
_IN_PIN = r"(?:[1-9]\d{2} ?\d{3})"
_ANY_POSTCODE = rf"(?:{_UK_POSTCODE}|{_CA_POSTCODE}|(?:[A-Z]{{2}}\s+)?{_US_ZIP}|{_IN_PIN})"
_STREET_WORD = r"[A-Za-z0-9'.\-]+"
# a street's name never contains these ("20 dollars on the road" is not an address)
_FUNCTION_WORDS = (r"(?i:on|the|in|at|to|of|for|a|an|my|your|our|their|his|her|and|or|with|from|by|down|up|along|"
                   r"across|off|over|near|past|via|per|is|was|are|it|this|that|dollars|euros|pounds|rupees|miles|km|"
                   r"minutes|hours|days|weeks|times)")
_UNIT = r"(?i:apt|apartment|flat|suite|unit|ste|floor|fl|room|rm)\.?\s*#?[\w\-]+"
_LOCALITY = r"(?:[A-Z][A-Za-z'.\-]*[A-Za-z](?![\w])\s?){1,3}"  # capitalised words only, never a postcode's letters
_STREET = re.compile(
    rf"(?:(?<![\w\-/]){_UNIT},?\s+)?"
    rf"(?<![\w\-/])\d{{1,5}}[A-Za-z]?(?:[-/]\d{{1,5}}[A-Za-z]?)?,?\s+"
    rf"(?:(?!{_FUNCTION_WORDS}\b){_STREET_WORD}\s+){{1,4}}?(?:(?i:{_UNAMBIGUOUS_SUFFIX})|{_CASED_SUFFIX})\b\.?"
    rf"(?!\s+[A-Z][a-z])"  # "3 St Patrick": St(reet) never comes before another capitalised word
    rf"(?:\s+(?:NE|NW|SE|SW|N|S|E|W)\b)?"
    rf"(?:,?\s*{_UNIT})?"
    rf"(?:,\s*{_LOCALITY}(?<!\s)){{0,2}}"
    rf"(?:,?\s*{_ANY_POSTCODE}(?![\w\-]))?")
_US_STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC "
              "ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY").split()
_US_CITY_STATE_ZIP = re.compile(rf"\b(?:[A-Z][a-z]+\s){{0,2}}[A-Z][a-z]+,\s(?:{'|'.join(_US_STATES)})\s{_US_ZIP}(?![\w\-])")
_STANDALONE_POSTCODE = re.compile(rf"(?<![\w\-]){_UK_POSTCODE}(?![\w\-])|(?<![\w\-]){_CA_POSTCODE}(?![\w\-])")
_CONTEXT_POSTCODE = re.compile(rf"(?<![\w\-])(?:{_US_ZIP}|{_IN_PIN})(?![\w\-])")
_POSTCODE_CUE = re.compile(r"\b(?:zip|zip\s*code|zipcode|post\s*code|postcode|postal\s*code|pin|pin\s*code|pincode)"
                           r"\s*(?:is|:|-)?\s*$", re.I)


def _addresses(text: str, ents: list[tuple[int, int, str]]) -> list[Span]:
    spans = [Span(m.start(), m.end(), "address") for m in _STREET.finditer(text)]
    spans += [Span(m.start(), m.end(), "address") for m in _US_CITY_STATE_ZIP.finditer(text)
              if not any(sp.start < m.end() and m.start() < sp.end for sp in spans)]

    def covered(s: int, e: int) -> bool:
        return any(sp.start < e and s < sp.end for sp in spans)

    for m in _STANDALONE_POSTCODE.finditer(text):
        if not covered(*m.span()):
            spans.append(Span(m.start(), m.end(), "address"))
    places = [(s, e) for s, e, label in ents if label in ("GPE", "LOC", "FAC")]
    for m in _CONTEXT_POSTCODE.finditer(text):
        s, e = m.span()
        if covered(s, e):
            continue
        before = text[max(0, s - 40):s]
        near_place = any(0 <= s - pe <= 6 and re.fullmatch(r"[\s,]*(?:[A-Z]{2}\s*)?", text[pe:s]) for _, pe in places)
        if _POSTCODE_CUE.search(before) or near_place:
            spans.append(Span(s, e, "address"))
    return spans


# ------------------------------------------------------------------ entry point
def find(text: str, kinds) -> list[Span]:
    """The `person` / `address` spans in `text` (only the kinds asked for), sorted and non-overlapping. Raises
    `DetectionFailed` when detection cannot run on this text."""
    wanted = [k for k in kinds if k in KINDS]
    if not wanted or not text.strip():
        return []
    if len(text) > max_chars():
        raise DetectionFailed(f"text of {len(text)} characters is over EVAL_PII_NER_MAX_CHARS ({max_chars()})")
    try:
        ents = _entities(text)
        # addresses are always found: a street named after a person ("221B Baker Street") is an address, never a name
        addresses = _addresses(text, ents)
        spans: list[Span] = list(addresses) if "address" in wanted else []
        if "person" in wanted:
            spans += [p for p in _persons(text, ents)
                      if not any(a.start < p.end and p.start < a.end for a in addresses)]
    except DetectionFailed:
        raise
    except Exception as exc:  # noqa: BLE001 - any model failure fails this one detection, never the process
        raise DetectionFailed(f"{type(exc).__name__}: {exc}") from None
    out: list[Span] = []
    for sp in sorted(spans, key=lambda x: (x.start, -x.end)):
        if out and sp.start < out[-1].end:
            continue
        out.append(sp)
    return out


def unavailable_policies(policies) -> list[tuple[int, str]]:
    """`(index, message)` for every `pii` policy in `policies` that lists `person` / `address` while detection is
    unavailable - such a policy is rejected at validation, never accepted to detect nothing (spec
    `agent-harness-policies`)."""
    needing = [(i, p) for i, p in enumerate(policies or [])
               if getattr(p, "type", None) == "pii" and set(p.config.types) & set(KINDS)]
    if not needing or available():
        return []
    reason = unavailable_reason()
    return [(i, f"policy '{p.id}' lists {', '.join(sorted(set(p.config.types) & set(KINDS)))}, but name and address "
                f"detection is unavailable: {reason}") for i, p in needing]
