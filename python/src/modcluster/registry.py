"""The ModCluster model catalog (core/registry/models.json)."""
from __future__ import annotations

import copy
import difflib
import json
import os
from typing import Any, Dict, List, Optional

from .errors import UnknownModelError

STATUSES = ("ready", "private", "in-progress")
BACKENDS = ("onnx", "cr4", "numpy", "lightgbm", "custom")
_DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "models.json")


def default_registry_path() -> str:
    return os.environ.get("MODCLUSTER_REGISTRY") or _DEFAULT_PATH


class Registry:
    """An in-memory view of models.json keyed by suite/model-name ids."""

    def __init__(self, data: Dict[str, Any]):
        self.schema_version = data.get("schema_version", 1)
        self._models: Dict[str, Dict[str, Any]] = {}
        for spec in data.get("models", []):
            self.add(spec)

    @classmethod
    def load(cls, path: Optional[str] = None) -> "Registry":
        with open(path or default_registry_path(), "r", encoding="utf-8") as f:
            return cls(json.load(f))

    def add(self, spec: Dict[str, Any]) -> None:
        mid = spec["id"]
        if "/" not in mid:
            raise ValueError("model ids look like suite/model-name, got %r" % mid)
        spec = dict(spec)
        spec.setdefault("suite", mid.split("/", 1)[0])
        spec.setdefault("name", mid.split("/", 1)[1])
        spec.setdefault("files", [])
        spec.setdefault("config", {})
        spec.setdefault("hf", None)
        spec.setdefault("status", "in-progress")
        self._models[mid] = spec

    def __contains__(self, model_id: str) -> bool:
        return model_id in self._models

    def __len__(self) -> int:
        return len(self._models)

    def ids(self) -> List[str]:
        return sorted(self._models)

    def suites(self) -> List[str]:
        return sorted({m["suite"] for m in self._models.values()})

    def get(self, model_id: str) -> Dict[str, Any]:
        try:
            return copy.deepcopy(self._models[model_id])
        except KeyError:
            close = difflib.get_close_matches(model_id, self._models.keys(), n=3, cutoff=0.5)
            hint = (" Did you mean: %s?" % ", ".join(close)) if close else ""
            raise UnknownModelError("Unknown model %r.%s Run 'modcluster models' to list ids." % (model_id, hint)) from None

    def list(self, suite: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        out = []
        for mid in self.ids():
            spec = self._models[mid]
            if suite and spec["suite"] != suite:
                continue
            if status and spec["status"] != status:
                continue
            out.append(copy.deepcopy(spec))
        return out
