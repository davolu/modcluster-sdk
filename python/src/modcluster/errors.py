"""Exception types raised by the ModCluster SDK."""
from __future__ import annotations


class ModClusterError(Exception):
    """Base class for every ModCluster error."""


class UnknownModelError(ModClusterError, KeyError):
    """The model id is not in the registry and no custom model was registered under it."""

    def __str__(self) -> str:  # KeyError quotes its message, keep it readable
        return str(self.args[0]) if self.args else "unknown model"


class ModelNotAvailableError(ModClusterError):
    """The model exists but its weights cannot be obtained (in progress, private, or offline)."""


class MemoryBudgetError(ModClusterError):
    """A single model is larger than the configured max_memory_mb."""


class BackendUnavailableError(ModClusterError):
    """An optional runtime dependency (onnxruntime, numpy, lightgbm...) is missing."""


class AuthenticationError(ModClusterError):
    """The API key is missing, rejected, or not allowed (HTTP 401 or 403)."""


class ModClusterAPIError(ModClusterError):
    """The ModCluster API returned a non-2xx response other than 401, 403, or 404."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code
