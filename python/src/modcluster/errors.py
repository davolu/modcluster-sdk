"""Exception types raised by the ModCluster SDK."""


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
