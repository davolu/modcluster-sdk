"""Pure NumPy backend for int8 .npz specialists (no ONNX Runtime needed)."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from ..errors import BackendUnavailableError
from .base import Backend

CHARS = "".join(chr(c) for c in range(32, 127)) + "\u20ac\u00a3\u20a6\u00a5"
CIDX = {c: i + 2 for i, c in enumerate(CHARS)}  # 0 pad, 1 unknown


def load_quantized(path: str):
    """Load an .npz where int8 tensors are stored as name.q + per-row scale name.s."""
    import numpy as np

    z = np.load(path, allow_pickle=False)
    weights, meta = {}, {}
    for k in z.files:
        if k == "__meta__":
            meta = json.loads(bytes(z[k]).decode("utf-8"))
        elif k.endswith(".q"):
            base = k[:-2]
            q = z[k].astype(np.float32)
            s = z[base + ".s"].astype(np.float32).reshape((-1,) + (1,) * (q.ndim - 1))
            weights[base] = q * s
        elif k.endswith(".s") and (k[:-2] + ".q") in z.files:
            continue
        else:
            weights[k] = z[k].astype(np.float32)
    return weights, meta


class NumpyBackend(Backend):
    name = "numpy"

    def __init__(self, spec: Dict[str, Any], paths: List[str], threads: Optional[int] = None):
        super().__init__(spec, paths, threads)
        try:
            import numpy  # noqa: F401
        except ImportError as e:
            raise BackendUnavailableError("The numpy backend needs: pip install 'modcluster[numpy]'") from e
        self.weights, self.meta = load_quantized(paths[0])
        self.decoder = self.config.get("decoder")

    def run(self, input_data: Any, **kwargs: Any) -> Any:
        if self.decoder == "charcnn-conventions":
            return self._conventions(str(input_data))
        raise NotImplementedError("%s has no numpy decoder configured yet" % self.spec["id"])

    def _conventions(self, s: str) -> Dict[str, Any]:
        import numpy as np

        W = self.weights
        L = int(self.config.get("max_chars", 400))
        c = np.zeros(L, np.int64)
        for i, ch in enumerate(s[:L]):
            c[i] = CIDX.get(ch, 1)
        E = W["emb"][c]
        n = max(1, int((c > 0).sum()))
        pooled = []
        for k in self.meta.get("kernels", [3, 5, 7]):
            w, b = W["conv%d.w" % k], W["conv%d.b" % k]
            pad = k // 2
            Ep = np.pad(E, ((pad, pad), (0, 0)))
            win = np.stack([Ep[i:i + L] for i in range(k)], 1).reshape(L, -1)
            y = np.maximum(win @ w.transpose(0, 2, 1).reshape(w.shape[0], -1).T + b, 0)
            pooled.append(y[:n].max(0))
        h = np.maximum(np.concatenate(pooled) @ W["fc.w"].T + W["fc.b"], 0)

        def head(name):
            return h @ W[name + ".w"].T + W[name + ".b"]

        cur = self.config.get("currencies") or []
        ci = int(head("h_cur").argmax())
        return {"dayfirst": bool(head("h_day").argmax()), "thousands3": bool(head("h_t3").argmax()),
                "currency": cur[ci] if ci < len(cur) else ci}
