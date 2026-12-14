"""Smoke test for an installed modcluster wheel: the App Builder's native runtime must load with NO C compiler available.

Run it with the Python that has the wheel installed:  python smoke_runtime.py
It hides every compiler (empty PATH, no CC), then checks that the bundled cr4gen binary is the one the SDK picks, and that
the binary starts and runs its own CPU self-check (--probe). Exit code 0 means a user without gcc or clang is fine."""
import os
import shutil
import subprocess
import sys
import tempfile

os.environ.pop("CC", None)
for k in ("MODCLUSTER_CR4GEN", "MODCLUSTER_CR4GEN_NO_BUNDLED", "MODCLUSTER_CR4GEN_VARIANT"):
    os.environ.pop(k, None)
empty = tempfile.mkdtemp()
os.environ["PATH"] = empty
for tool in ("gcc", "cc", "clang", "cl", "clang-cl", "g++"):
    assert shutil.which(tool) is None, "%s is still on PATH" % tool

import modcluster  # noqa: E402
from modcluster.builder import runtime as RT  # noqa: E402

assert RT._compilers() == [], "a compiler was found: %r" % RT._compilers()
cache = tempfile.mkdtemp()
exe, compiled = RT.ensure_runtime(cache)
assert not compiled and RT.LAST.get("source") == "bundled", "expected the bundled runtime, got %r (%s)" % (RT.LAST, exe)
assert os.path.commonpath([os.path.dirname(exe), RT.BIN_DIR]) == RT.BIN_DIR, exe
r = subprocess.run([exe, "--probe"], capture_output=True, text=True, timeout=60)
assert r.returncode == 0 and "cr4gen-probe ok" in r.stdout, (r.returncode, r.stdout, r.stderr)
variants = [v["name"] for v in RT.bundled_variants()]
print("modcluster %s | %s %s | bundled variants: %s | using: %s | %s" % (
    modcluster.__version__, sys.platform, os.uname().machine if hasattr(os, "uname") else "", variants, RT.LAST["variant"], r.stdout.strip()))
print("OK: runtime loads without a C compiler (%d bytes)" % os.path.getsize(exe))
