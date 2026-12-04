"""Deterministic text extractors. Pure functions over strings: no state, no randomness (E3).

Every extractor returns character offsets into the original text so findings can be
verified against the transcript (E5).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------- sentences

_SENT_RE = re.compile(r"[^.?!;]+[.?!;]*")


def sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) offsets of sentence-like chunks, whitespace-trimmed."""
    out = []
    for m in _SENT_RE.finditer(text):
        s, e = m.start(), m.end()
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            out.append((s, e))
    return out


def sentence_at(text: str, pos: int) -> tuple[int, int]:
    for s, e in sentences(text):
        if s <= pos < e:
            return s, e
    return 0, len(text)


# ---------------------------------------------------------------- phrase matching


def compile_phrases(phrases: list[str]) -> re.Pattern:
    """Word-bounded, case-insensitive alternation. Phrases may contain regex (from config)."""
    alts = sorted(phrases, key=len, reverse=True)
    return re.compile(r"(?<![\w])(?:" + "|".join(alts) + r")(?![\w])", re.IGNORECASE)


_NEG_RE = re.compile(
    r"\b(not|never|cannot|can't|cant|can ?not|won't|wont|unable|no|don't|dont|isn't|aren't|nobody|neither)\b",
    re.IGNORECASE,
)


def is_negated(text: str, pos: int, window_words: int = 4) -> bool:
    """True if a negation word appears within `window_words` words before `pos`
    in the same sentence. Deliberately simple and documented as a limitation."""
    s, _ = sentence_at(text, pos)
    prefix = text[s:pos]
    # Only look inside the current clause: in "If you don't pay, we will come to your house"
    # the "don't" belongs to the condition, not to the threat.
    prefix = re.split(r"[,:;]|\b(?:but|so|and|then|otherwise|or else)\b", prefix, flags=re.IGNORECASE)[-1]
    words = re.findall(r"[\w']+", prefix)
    recent = words[-window_words:]
    if any(w.lower() in ("if", "unless") for w in words):
        return False  # "if you don't pay ..." is a conditional threat, not a negated demand
    return any(_NEG_RE.fullmatch(w) for w in recent)


# ---------------------------------------------------------------- amounts

_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
_SCALES = {"hundred": 100, "thousand": 1_000, "lakh": 100_000, "lakhs": 100_000,
           "lac": 100_000, "crore": 10_000_000, "crores": 10_000_000}
_NUMWORDS = set(_UNITS) | set(_TENS) | set(_SCALES)

_CURRENCY = r"(?:₹|rs\.?|inr|rupees?)"
_SCALE_SUFFIX = r"(?:\s*(?:lakhs?|lac|crores?|thousand|k))?"
_DIGIT_AMT = re.compile(
    rf"(?:{_CURRENCY}\s*(?P<a>\d[\d,]*(?:\.\d+)?){_SCALE_SUFFIX})"
    rf"|(?:(?P<b>\d[\d,]*(?:\.\d+)?){_SCALE_SUFFIX}\s*{_CURRENCY})",
    re.IGNORECASE,
)
_WORD_TOKEN = re.compile(r"[a-z]+", re.IGNORECASE)


@dataclass(frozen=True)
class Amount:
    value: float
    start: int
    end: int


def _scale_of(s: str) -> int:
    s = s.lower().strip()
    if s in ("k", "thousand"):
        return 1_000
    if s.startswith("lakh") or s == "lac":
        return 100_000
    if s.startswith("crore"):
        return 10_000_000
    return 1


def words_to_number(tokens: list[str]) -> int | None:
    total, current = 0, 0
    seen = False
    for tok in tokens:
        w = tok.lower()
        if w == "and":
            continue
        if w in _UNITS:
            current += _UNITS[w]
        elif w in _TENS:
            current += _TENS[w]
        elif w == "hundred":
            current = (current or 1) * 100
        elif w in _SCALES:
            total += (current or 1) * _SCALES[w]
            current = 0
        else:
            return None
        seen = True
    return total + current if seen else None


def find_amounts(text: str) -> list[Amount]:
    found: list[Amount] = []
    for m in _DIGIT_AMT.finditer(text):
        raw = m.group("a") or m.group("b")
        val = float(raw.replace(",", ""))
        tail = m.group(0)[m.group(0).lower().find(raw.lower()) + len(raw):]
        sm = re.search(r"lakhs?|lac|crores?|thousand|\bk\b|(?<=\d)k", tail, re.IGNORECASE)
        if sm:
            val *= _scale_of(sm.group(0))
        found.append(Amount(val, m.start(), m.end()))

    # spelled-out amounts, e.g. "twelve thousand four hundred and fifty rupees"
    toks = [(m.group(0), m.start(), m.end()) for m in _WORD_TOKEN.finditer(text)]
    i = 0
    while i < len(toks):
        if toks[i][0].lower() in _NUMWORDS:
            j = i
            while j < len(toks) and (toks[j][0].lower() in _NUMWORDS or
                                     (toks[j][0].lower() == "and" and j + 1 < len(toks)
                                      and toks[j + 1][0].lower() in _NUMWORDS)):
                j += 1
            nxt = toks[j][0].lower() if j < len(toks) else ""
            if re.fullmatch(r"rupees?|rs|inr", nxt):
                val = words_to_number([t[0] for t in toks[i:j]])
                s0, e0 = toks[i][1], toks[j][2]
                overlaps = any(a.start < e0 and s0 < a.end for a in found)
                if val is not None and not overlaps and toks[i][0].lower() not in _SCALES:
                    found.append(Amount(float(val), s0, e0))
            i = j + 1
        else:
            i += 1
    found.sort(key=lambda a: (a.start, a.end))
    return found


# ---------------------------------------------------------------- identifiers

_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE)
_DIGIT_RUN = re.compile(r"(?<!\d)(?<!\d[,.])\d(?:[ -]?\d){8,18}(?!\d)(?![,.]\d)")
_MOBILE = re.compile(r"^(?:91)?[6-9]\d{9}$")
_TOLLFREE = re.compile(r"^1800\d{6,7}$")

# Verhoeff tables (Aadhaar checksum)
_VD = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
       [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
       [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
       [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_VP = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
       [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
       [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VD[c][_VP[i % 8][int(ch)]]
    return c == 0


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class Identifier:
    kind: str  # PAN | AADHAAR | CARD | ACCOUNT | PHONE
    start: int
    end: int


def find_identifiers(text: str) -> list[Identifier]:
    out = [Identifier("PAN", m.start(), m.end()) for m in _PAN.finditer(text)]
    for m in _DIGIT_RUN.finditer(text):
        d = re.sub(r"\D", "", m.group(0))
        plus = m.start() > 0 and text[m.start() - 1] == "+"
        if (len(d) == 10 and _MOBILE.match(d)) or (plus and _MOBILE.match(d)) or _TOLLFREE.match(d):
            kind = "PHONE"
        elif len(d) == 12 and d[0] not in "01" and verhoeff_ok(d):
            kind = "AADHAAR"
        elif 13 <= len(d) <= 19 and luhn_ok(d):
            kind = "CARD"
        else:
            kind = "ACCOUNT"
        out.append(Identifier(kind, m.start(), m.end()))
    out.sort(key=lambda x: (x.start, x.end))
    return out


def redact(text: str) -> str:
    """Mask every identifier, keeping the last 4 digits."""
    ids = find_identifiers(text)
    for ident in reversed(ids):
        chunk = text[ident.start:ident.end]
        keep = re.sub(r"\W", "", chunk)[-4:]
        text = text[:ident.start] + f"[{ident.kind}:XXXX{keep}]" + text[ident.end:]
    return text
