"""ModCluster: specialist AI models, hosted or on your own machine.

    import modcluster as mc
    mc.run("privacy/pii-detector", "Email jane@acme.com")
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Sequence

from ._version import __version__
from .auth import remove_credentials, save_credentials
from .client import ModCluster, Pipeline, StopIf
from .errors import (AuthenticationError, BackendUnavailableError, MemoryBudgetError, ModClusterAPIError,
                     ModClusterError, ModelNotAvailableError, UnknownModelError)
from .registry import Registry
from .support import SupportWorkspaces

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


def support():
    """Private Support workspaces on modcluster.com: create a workspace, add docs, chat with them."""
    return default_client().support()


def login(api_key: str) -> str:
    """Save an API key to ~/.modcluster/credentials.json (mode 0600)."""
    return save_credentials(api_key)


def logout() -> bool:
    """Remove the saved API key. Returns True when a file was deleted."""
    return remove_credentials()


__all__ = ["ModCluster", "Pipeline", "Registry", "run", "run_many", "pipeline", "list_models", "pull", "info", "clear_cache",
           "default_client", "support", "SupportWorkspaces", "login", "logout", "ModClusterError", "UnknownModelError", "ModelNotAvailableError",
           "MemoryBudgetError", "BackendUnavailableError", "AuthenticationError", "ModClusterAPIError", "__version__"]
