"""Evidence construction and verification (E5, E9)."""
from __future__ import annotations

import hashlib

from .extract import redact
from .models import Call, Evidence

MAX_QUOTE = 160


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_evidence(call: Call, turn_id: int, start: int, end: int, deterministic: bool = True) -> Evidence:
    text = call.turns[turn_id].text
    if not (0 <= start < end <= len(text)):
        raise ValueError(f"evidence offsets out of range for turn {turn_id}: {start}:{end}")
    quote = text[start:end]
    shown = redact(quote)
    if len(shown) > MAX_QUOTE:
        shown = shown[:MAX_QUOTE - 1] + "…"
    return Evidence(turn_id, start, end, sha256(quote), shown, deterministic)


def verify_evidence(call: Call, ev: Evidence) -> bool:
    """E5: the evidence must resolve to exactly the quoted transcript substring."""
    if not 0 <= ev.turn_id < len(call.turns):
        return False
    text = call.turns[ev.turn_id].text
    if not (0 <= ev.start < ev.end <= len(text)):
        return False
    return sha256(text[ev.start:ev.end]) == ev.quote_sha256
