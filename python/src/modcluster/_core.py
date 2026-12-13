"""Optional ctypes bridge to the shared C core (libmodcluster_core), with a pure-Python fallback."""
from __future__ import annotations

import ctypes
import os
import struct
from typing import Any, Dict, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_CANDIDATES = [
    os.environ.get("MODCLUSTER_CORE_LIB", ""),
    os.path.join(_HERE, "libmodcluster_core.so"),
    os.path.join(_HERE, "libmodcluster_core.dylib"),
    os.path.normpath(os.path.join(_HERE, "..", "..", "..", "core", "build", "libmodcluster_core.so")),
]


class _Header(ctypes.Structure):
    _fields_ = [("magic", ctypes.c_char * 5), ("grouped", ctypes.c_int)] + [
        (n, ctypes.c_uint32) for n in ("vocab_size", "d_model", "n_layers", "d_inner", "d_state", "dt_rank")]


def _load() -> Optional[ctypes.CDLL]:
    for path in _CANDIDATES:
        if path and os.path.isfile(path):
            try:
                lib = ctypes.CDLL(path)
                lib.mc_version.restype = ctypes.c_char_p
                lib.mc_cr4_read_header.argtypes = [ctypes.c_char_p, ctypes.POINTER(_Header)]
                return lib
            except OSError:
                continue
    return None


LIB = _load()
HEADER_BYTES = 28


def core_version() -> Optional[str]:
    return LIB.mc_version().decode() if LIB else None


def read_cr4_header(path: str) -> Dict[str, Any]:
    """Parse the 28-byte .cr4 / .cr4g header (magic + 6 little-endian uint32 dims)."""
    names = ("vocab_size", "d_model", "n_layers", "d_inner", "d_state", "dt_rank")
    if LIB is not None:
        h = _Header()
        st = LIB.mc_cr4_read_header(path.encode(), ctypes.byref(h))
        if st != 0:
            raise ValueError("%s is not a valid cr4 file (core status %d)" % (path, st))
        out = {n: int(getattr(h, n)) for n in names}
        out["grouped"] = bool(h.grouped)
        out["via"] = "c-core"
        return out
    with open(path, "rb") as f:
        buf = f.read(HEADER_BYTES)
    if len(buf) < HEADER_BYTES or buf[:3] != b"CR4" or buf[3:4] not in (b"G", b"\x01"):
        raise ValueError("%s is not a valid cr4 file" % path)
    out = dict(zip(names, struct.unpack("<6I", buf[4:28])))
    out["grouped"] = buf[3:4] == b"G"
    out["via"] = "python"
    return out
