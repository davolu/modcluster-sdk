"""ModCluster: run tiny CPU-only specialist AI models locally. Zero GPU required.

    import modcluster as mc
    mc.run("privacy/pii-detector", "Email jane@acme.com")
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Sequence

from .client import ModCluster, Pipeline, StopIf
from .errors import (BackendUnavailableError, MemoryBudgetError, ModClusterError, ModelNotAvailableError,
                     UnknownModelError)
from .registry import Registry

__version__ = "0.1.0"

_default: Optional[ModCluster] = None
_default_lock = threading.Lock()


def default_client() -> ModCluster:
    global _default
    with _default_lock:
        if _default is None:
            _default = ModCluster()
        return _default


def run(model_id: str, input_data: Any, **kwargs: Any) -> Any:
    return default_client().run(model_id, input_data, **kwargs)


def run_many(model_ids: Sequence[str], input_data: Any, max_workers: Optional[int] = None, **kwargs: Any) -> Dict[str, Any]:
    return default_client().run_many(model_ids, input_data, max_workers=max_workers, **kwargs)


def pipeline(model_ids: Sequence[str], stop_if: Optional[StopIf] = None, max_memory_mb: Optional[float] = None) -> Pipeline:
    return default_client().pipeline(model_ids, stop_if=stop_if, max_memory_mb=max_memory_mb)


def list_models(suite: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
    return default_client().list_models(suite=suite, status=status)


def pull(model_id: str) -> List[str]:
    return default_client().pull(model_id)


def info(model_id: str) -> Dict[str, Any]:
    return default_client().info(model_id)


def clear_cache(model_id: Optional[str] = None) -> None:
    default_client().clear_cache(model_id)


__all__ = ["ModCluster", "Pipeline", "Registry", "run", "run_many", "pipeline", "list_models", "pull", "info", "clear_cache",
           "default_client", "ModClusterError", "UnknownModelError", "ModelNotAvailableError", "MemoryBudgetError",
           "BackendUnavailableError", "__version__"]
