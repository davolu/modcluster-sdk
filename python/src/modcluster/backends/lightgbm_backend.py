"""LightGBM backend: one or more boosters (text model files) over numeric feature rows."""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ..errors import BackendUnavailableError
from .base import Backend


class LightGBMBackend(Backend):
    name = "lightgbm"

    def __init__(self, spec: Dict[str, Any], paths: List[str], threads: Optional[int] = None):
        super().__init__(spec, paths, threads)
        try:
            import lightgbm as lgb
        except ImportError as e:
            raise BackendUnavailableError("The lightgbm backend needs: pip install 'modcluster[lightgbm]'") from e
        self.boosters = {os.path.splitext(os.path.basename(p))[0]: lgb.Booster(model_file=p) for p in paths}

    @property
    def num_features(self) -> Dict[str, int]:
        return {k: b.num_feature() for k, b in self.boosters.items()}

    def run(self, input_data: Any, **kwargs: Any) -> Any:
        import numpy as np

        if isinstance(input_data, dict) and set(input_data) <= set(self.boosters):
            items = input_data.items()
        else:
            items = ((k, input_data) for k in self.boosters)
        out = {}
        for name, rows in items:
            X = np.asarray(rows, dtype=np.float64)
            single = X.ndim == 1
            if single:
                X = X[None, :]
            p = self.boosters[name].predict(X, num_threads=self.threads)
            out[name] = float(p[0]) if single else [float(x) for x in p]
        return out
