"""Semantic second stage: a small, dependency-free intent classifier.

Why it exists: the deterministic lexicons have high precision but miss paraphrases
("It would be a shame if…"). This layer catches some of those. Its hits are always
emitted as non-deterministic evidence, so the engine can only turn them into REVIEW,
never VIOLATION (E6).

Model: hashed word 1-2 grams + character 3-5 grams -> multinomial logistic regression,
trained with SGD at load time on config/semantic_corpus.json.
Determinism (E3): features use zlib.crc32 (Python's hash() is randomised per process),
training order comes from a seeded RNG, epochs are fixed, and probabilities are rounded.
"""
from __future__ import annotations

import json
import math
import random
import re
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DIM = 1 << 18
_WORD = re.compile(r"[a-z0-9']+")


def features(text: str) -> dict[int, float]:
    words = _WORD.findall(text.lower())
    grams = [f"w:{w}" for w in words]
    grams += [f"b:{a}_{b}" for a, b in zip(words, words[1:])]
    for w in words:
        p = f"#{w}#"
        for n in (3, 4, 5):
            grams += [f"c:{p[i:i + n]}" for i in range(max(0, len(p) - n + 1))]
    feats: dict[int, float] = {}
    for g in grams:
        h = zlib.crc32(g.encode("utf-8")) % DIM
        feats[h] = 1.0
    norm = math.sqrt(len(feats)) or 1.0
    return {k: v / norm for k, v in feats.items()}


@dataclass(frozen=True)
class Prediction:
    label: str
    probs: dict[str, float]


class IntentModel:
    def __init__(self, labels: list[str], weights: dict[int, list[float]], bias: list[float], version: str):
        self.labels = labels
        self.w = weights
        self.b = bias
        self.version = version
        self._cache: dict[str, Prediction] = {}
        self.cache_enabled = True  # agents mostly read scripted lines, so caching is realistic
        self.hits = self.misses = 0

    def predict(self, text: str) -> Prediction:
        hit = self._cache.get(text) if self.cache_enabled else None
        if hit is not None:
            self.hits += 1
        else:
            self.misses += 1
            hit = self._predict(text)
            if self.cache_enabled and len(self._cache) < 200_000:
                self._cache[text] = hit
        return hit

    def _predict(self, text: str) -> Prediction:
        scores = list(self.b)
        for f, v in features(text).items():
            row = self.w.get(f)
            if row is not None:
                for k in range(len(scores)):
                    scores[k] += row[k] * v
        m = max(scores)
        exps = [math.exp(s - m) for s in scores]
        z = sum(exps)
        probs = {lab: round(e / z, 6) for lab, e in zip(self.labels, exps)}
        best = max(self.labels, key=lambda lab: (probs[lab], lab))
        return Prediction(best, probs)


def train(corpus: dict[str, list[str]], epochs: int = 40, lr: float = 0.5, l2: float = 1e-4,
          seed: int = 13, version: str = "") -> IntentModel:
    labels = sorted(corpus)
    data = [(features(t), labels.index(lab)) for lab in labels for t in corpus[lab]]
    w: dict[int, list[float]] = {}
    b = [0.0] * len(labels)
    rng = random.Random(seed)
    order = list(range(len(data)))
    for ep in range(epochs):
        rng.shuffle(order)
        step = lr / (1 + 0.1 * ep)
        for i in order:
            x, y = data[i]
            scores = list(b)
            for f, v in x.items():
                row = w.get(f)
                if row is not None:
                    for k in range(len(labels)):
                        scores[k] += row[k] * v
            m = max(scores)
            exps = [math.exp(s - m) for s in scores]
            z = sum(exps)
            grad = [e / z for e in exps]
            grad[y] -= 1.0
            for k in range(len(labels)):
                b[k] -= step * grad[k]
            for f, v in x.items():
                row = w.setdefault(f, [0.0] * len(labels))
                for k in range(len(labels)):
                    row[k] -= step * (grad[k] * v + l2 * row[k])
    return IntentModel(labels, w, b, version)


@lru_cache(maxsize=4)
def load_model(path: str) -> IntentModel:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return train(raw["labels"], version=raw.get("version", ""))


def corpus_sentences(path: str) -> list[str]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [t for texts in raw["labels"].values() for t in texts]
