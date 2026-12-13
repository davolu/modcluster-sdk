"""ONNX Runtime backend (CPUExecutionProvider) for the int8 ONNX specialists."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..errors import BackendUnavailableError
from .base import Backend
from .text import bio_spans, char_id, redact, viterbi


class OnnxBackend(Backend):
    name = "onnx"

    def __init__(self, spec: Dict[str, Any], paths: List[str], threads: Optional[int] = None):
        super().__init__(spec, paths, threads)
        try:
            import numpy as np  # noqa: F401
            import onnxruntime as ort
        except ImportError as e:
            raise BackendUnavailableError("The onnx backend needs: pip install 'modcluster[onnx]'") from e
        model_path = next((p for p in paths if p.endswith(".onnx")), paths[0])
        so = ort.SessionOptions()
        so.intra_op_num_threads = self.threads
        so.inter_op_num_threads = 1
        self.session = ort.InferenceSession(model_path, so, providers=["CPUExecutionProvider"])
        self.input_names = [i.name for i in self.session.get_inputs()]
        self.output_names = [o.name for o in self.session.get_outputs()]
        self.tokenizer = None
        tok = next((p for p in paths if p.endswith("tokenizer.json")), None)
        if tok:
            try:
                from tokenizers import Tokenizer
            except ImportError as e:
                raise BackendUnavailableError("This model needs: pip install 'modcluster[tokenizers]'") from e
            self.tokenizer = Tokenizer.from_file(tok)

    def run(self, input_data: Any, **kwargs: Any) -> Any:
        pre = self.config.get("preprocess", "raw")
        if pre == "char-ids" and isinstance(input_data, str):
            return self._tag_chars(input_data)
        if pre == "bpe-ids" and isinstance(input_data, str):
            if self.tokenizer is None:
                raise BackendUnavailableError("%s needs a tokenizer.json next to the model" % self.spec["id"])
            return self._classify(self.tokenizer.encode(input_data).ids)
        if isinstance(input_data, (list, tuple)) and all(isinstance(x, int) for x in input_data):
            return self._classify(list(input_data))
        return self._raw(input_data)

    def _raw(self, feeds: Any) -> Dict[str, Any]:
        import numpy as np

        if not isinstance(feeds, dict):
            if len(self.input_names) != 1:
                raise ValueError("%s takes inputs %s: pass a dict" % (self.spec["id"], self.input_names))
            feeds = {self.input_names[0]: feeds}
        arrays = {}
        for i in self.session.get_inputs():
            a = np.asarray(feeds[i.name])
            arrays[i.name] = a.astype(np.int64) if "int64" in i.type else a.astype(np.float32)
        outs = self.session.run(None, arrays)
        return {n: o for n, o in zip(self.output_names, outs)}

    def _classify(self, ids: List[int]) -> Dict[str, Any]:
        import numpy as np

        maxt = int(self.config.get("max_tokens", 0))
        if maxt and len(ids) > maxt:  # keep the head and the tail of long inputs
            ids = ids[:maxt * 3 // 4] + ids[-(maxt - maxt * 3 // 4):]
        ids = ids + [0] * max(0, 8 - len(ids))
        logits = self.session.run(None, {self.input_names[0]: np.array([ids], dtype=np.int64)})[0][0]
        p = np.exp(logits - logits.max())
        p = p / p.sum()
        labels = self.config.get("labels") or [str(i) for i in range(len(p))]
        k = int(p.argmax())
        out: Dict[str, Any] = {"label": labels[k], "confidence": round(float(p[k]), 4),
                               "probs": {l: round(float(x), 4) for l, x in zip(labels, p)}}
        if "block_labels" in self.config:
            out["blocked"] = labels[k] in self.config["block_labels"]
        return out

    def _tag_chars(self, text: str) -> Dict[str, Any]:
        import numpy as np

        labels = self.config["labels"]
        maxc = int(self.config.get("max_chars", 1024))
        overlap = 128
        starts = list(range(0, max(1, len(text) - overlap), maxc - overlap)) if len(text) > maxc else [0]
        ents: List[Dict[str, Any]] = []
        for off in starts:
            chunk = text[off:off + maxc]
            ids = [char_id(c) for c in chunk] + [0] * max(0, 8 - len(chunk))
            outs = self.session.run(None, {self.input_names[0]: np.array([ids], dtype=np.int64)})
            em = outs[0][0][:len(chunk)]
            if len(outs) == 4:  # emissions + CRF transitions, start and end scores
                path = viterbi(em, outs[1], outs[2], outs[3])
            else:
                path = em.argmax(-1).tolist()
            for e in bio_spans(chunk, path, labels):
                e["start"] += off
                e["end"] += off
                if not any(x["start"] <= e["start"] < x["end"] for x in ents):
                    ents.append(e)
        ents.sort(key=lambda e: e["start"])
        red = redact(text, ents)
        out: Dict[str, Any] = {"entities": ents, "redacted_text": red["redacted_text"], "mapping": red["mapping"]}
        if self.config.get("emit") == "redacted":
            out["text"] = red["redacted_text"]
        return out
