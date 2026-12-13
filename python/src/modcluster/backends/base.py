"""Backend interface: one loaded model that turns an input into a JSON-friendly output."""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional


class Backend:
    name = "base"

    def __init__(self, spec: Dict[str, Any], paths: List[str], threads: Optional[int] = None):
        self.spec = spec
        self.paths = paths
        self.config = spec.get("config") or {}
        self.threads = threads or int(os.environ.get("MODCLUSTER_THREADS", "1"))

    @property
    def memory_bytes(self) -> int:
        return sum(os.path.getsize(p) for p in self.paths if os.path.isfile(p))

    def run(self, input_data: Any, **kwargs: Any) -> Any:
        raise NotImplementedError

    def close(self) -> None:
        pass


class CallableBackend(Backend):
    """Wraps a plain Python function, used for custom models and tests."""

    name = "custom"

    def __init__(self, spec: Dict[str, Any], fn: Callable[..., Any], size_bytes: int = 0):
        super().__init__(spec, [])
        self.fn = fn
        self._size = size_bytes

    @property
    def memory_bytes(self) -> int:
        return self._size

    def run(self, input_data: Any, **kwargs: Any) -> Any:
        return self.fn(input_data, **kwargs)
