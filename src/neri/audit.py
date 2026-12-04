"""Append-only, hash-chained audit log (E8).

Each line: {"seq": n, "prev": <hash of line n-1>, "record": {...}, "hash": sha256(prev + canonical(record) + seq)}.
Editing, deleting, inserting or reordering any line breaks verification at that index.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .ingest import canonical_json

GENESIS = "0" * 64


def _entry_hash(seq: int, prev: str, record: dict) -> str:
    payload = f"{seq}|{prev}|{canonical_json(record)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seq, self._prev = 0, GENESIS
        if self.path.exists():
            ok, bad, n, last = _scan(self.path)
            if not ok:
                raise RuntimeError(f"refusing to append: audit log corrupt at entry {bad}")
            self._seq, self._prev = n, last

    def append(self, record: dict) -> str:
        h = _entry_hash(self._seq, self._prev, record)
        line = canonical_json({"seq": self._seq, "prev": self._prev, "record": record, "hash": h})
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        self._seq, self._prev = self._seq + 1, h
        return h


def _scan(path: Path) -> tuple[bool, int, int, str]:
    prev, seq = GENESIS, 0
    with path.open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            try:
                e = json.loads(line)
                ok = (e["seq"] == i and e["prev"] == prev
                      and e["hash"] == _entry_hash(i, prev, e["record"]))
            except (ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                return False, i, i, prev
            prev, seq = e["hash"], i + 1
    return True, -1, seq, prev


def verify(path: str | Path) -> tuple[bool, int]:
    """Returns (ok, index_of_first_bad_entry or -1)."""
    ok, bad, _, _ = _scan(Path(path))
    return ok, bad


def records(path: str | Path, start: int = 0):
    """Yield (index, record) for entries from `start` on. Verifies the chain first."""
    ok, bad = verify(path)
    if not ok:
        raise ValueError(f"audit log corrupt at entry {bad}")
    with Path(path).open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i >= start:
                yield i, json.loads(line)["record"]


def head(path: str | Path) -> tuple[int, str]:
    """(number of entries, hash of the last entry). Store this OUTSIDE the log (ticket, email,
    WORM bucket): it is what makes tail truncation and whole-chain replacement detectable."""
    ok, bad, n, last = _scan(Path(path))
    if not ok:
        raise ValueError(f"audit log corrupt at entry {bad}")
    return n, last


def verify_against(path: str | Path, entries: int, head_hash: str) -> tuple[bool, str]:
    """Check the chain AND that it still contains the anchored checkpoint (entries, head_hash)."""
    ok, bad, n, _ = _scan(Path(path))
    if not ok:
        return False, f"chain broken at entry {bad}"
    if n < entries:
        return False, f"log truncated: {n} entries, checkpoint expects at least {entries}"
    prev = GENESIS
    with Path(path).open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if i == entries - 1:
                got = json.loads(line)["hash"]
                return (True, "matches checkpoint") if got == head_hash else \
                    (False, f"entry {i} hash differs from checkpoint: chain was replaced")
    return (entries == 0 and head_hash == GENESIS), "empty checkpoint"
