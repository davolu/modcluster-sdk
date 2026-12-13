"""Shared text helpers: char ids, CRF Viterbi decoding, BIO span extraction, redaction."""
from __future__ import annotations

from typing import Any, Dict, List, Sequence


def char_id(c: str) -> int:
    o = ord(c)
    return o if o < 256 else 256 + (o % 255)


def viterbi(em, trans, start, end) -> List[int]:
    import numpy as np

    L, T = em.shape
    score = start + em[0]
    bp = np.zeros((L, T), dtype=np.int32)
    for t in range(1, L):
        s = score[:, None] + trans
        bp[t] = s.argmax(0)
        score = s.max(0) + em[t]
    best = [int((score + end).argmax())]
    for t in range(L - 1, 0, -1):
        best.append(int(bp[t][best[-1]]))
    return best[::-1]


def bio_spans(text: str, tags: Sequence[int], labels: Sequence[str]) -> List[Dict[str, Any]]:
    spans, cur = [], None
    for i, t in enumerate(tags):
        lab = labels[t]
        if lab == "O":
            if cur:
                spans.append(cur)
                cur = None
            continue
        prefix, typ = lab.split("-", 1)
        if cur and typ == cur[2] and prefix == "I":
            cur[1] = i + 1
        else:
            if cur:
                spans.append(cur)
            cur = [i, i + 1, typ]
    if cur:
        spans.append(cur)
    out = []
    for s, e, typ in spans:
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            out.append({"type": typ, "value": text[s:e], "start": s, "end": e})
    return out


def redact(text: str, entities: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Replace each entity with a typed placeholder like [EMAIL_1]; returns text and the reverse mapping."""
    counters: Dict[str, int] = {}
    mapping: Dict[str, str] = {}
    pieces, last = [], 0
    for e in sorted(entities, key=lambda x: x["start"]):
        if e["start"] < last:
            continue
        counters[e["type"]] = counters.get(e["type"], 0) + 1
        tag = "[%s_%d]" % (e["type"], counters[e["type"]])
        mapping[tag] = e["value"]
        pieces.append(text[last:e["start"]])
        pieces.append(tag)
        last = e["end"]
    pieces.append(text[last:])
    return {"redacted_text": "".join(pieces), "mapping": mapping}
