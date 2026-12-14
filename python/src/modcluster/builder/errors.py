from __future__ import annotations

from ..errors import ModClusterError


class BuildError(ModClusterError):
    """The App Builder could not run (missing Node.js, npm, a C compiler, or weights)."""
