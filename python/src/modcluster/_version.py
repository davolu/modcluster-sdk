"""Package version. Kept separate so HTTP code and __init__ can share it without a cycle."""

__version__ = "0.2.2"
USER_AGENT = "modcluster-sdk/" + __version__
