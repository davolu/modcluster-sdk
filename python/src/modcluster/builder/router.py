"""Prompt router: picks the spec planner (short request) or the spec extractor (detailed request).

A character n-gram (2-4, word-bounded) TF-IDF + logistic regression classifier, loaded from router.json
(shipped with nextjs/spec-planner) and scored in pure Python."""
from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, Tuple

_WS = re.compile(r"\s\s+")


class Router:
    def __init__(self, data: Dict[str, Any]):
        if data.get("format") != "modcluster-router-v1":
            raise ValueError("unsupported router format %r" % data.get("format"))
        self.lo, self.hi = data["ngram_range"]
        self.index = {g: i for i, g in enumerate(data["ngrams"])}
        self.idf = data["idf"]
        self.coef = data["coef"]
        self.intercept = float(data["intercept"])

    @classmethod
    def load(cls, path: str) -> "Router":
        with open(path, "r", encoding="utf-8") as f:
            return cls(json.load(f))

    def _counts(self, text: str) -> Dict[str, int]:
        text = _WS.sub(" ", text.lower())
        counts: Dict[str, int] = {}
        for word in text.split():
            w = " " + word + " "
            for n in range(self.lo, self.hi + 1):
                off = 0
                counts[w[0:n]] = counts.get(w[0:n], 0) + 1
                while off + n < len(w):
                    off += 1
                    g = w[off:off + n]
                    counts[g] = counts.get(g, 0) + 1
                if off == 0:
                    break
        return counts

    def p_detailed(self, prompt: str) -> float:
        vec: Dict[int, float] = {}
        for g, c in self._counts(prompt).items():
            i = self.index.get(g)
            if i is not None:
                vec[i] = (1.0 + math.log(c)) * self.idf[i]
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        z = self.intercept + sum(v / norm * self.coef[i] for i, v in vec.items())
        return 1.0 / (1.0 + math.exp(-z))

    def route(self, prompt: str) -> Tuple[str, float]:
        """Returns ("planner" or "extractor", probability that the prompt is a detailed request)."""
        p = self.p_detailed(prompt)
        return ("extractor" if p >= 0.5 else "planner"), round(p, 3)
