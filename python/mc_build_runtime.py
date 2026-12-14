"""Build the cr4gen native runtime into the wheel (used by setup.py when MODCLUSTER_BUILD_RUNTIME=1, i.e. in CI).

Produces, under `modcluster/builder/runtime/bin/` in the build tree:
  cr4gen-generic[.exe]   portable C, any CPU of the wheel's architecture
  cr4gen-avx2[.exe]      x86-64 only: the same C compiled for AVX2 with FMA contraction off (bit-identical results to generic)
  cr4gen-avx512[.exe]    x86-64 only: hand-written AVX-512 + F16C kernels
  manifest.json          variant names and the CPU features each one needs

The runtime has no third-party dependencies (it uses its own small thread pool, not OpenMP), so the binaries need nothing
beyond the C library. This file is build tooling only; it never runs on a user's machine."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "src", "modcluster", "builder", "runtime", "cr4gen.c")
BIN_REL = os.path.join("modcluster", "builder", "runtime", "bin")
X86 = platform.machine().lower() in ("x86_64", "amd64", "x64", "i686", "i386")
ORDER = ["avx512", "avx2", "generic"]   # fastest first
REQUIRES = {"generic": [], "avx2": ["avx2"], "avx512": ["avx512f", "f16c"]}   # CPU features each variant needs


def log(msg):
    print("[build_runtime] " + msg, flush=True)


def _unix_compilers():
    out = []
    for c in (os.environ.get("CC"), "cc", "gcc", "clang"):
        if c and shutil.which(c.split()[0]) and c not in out:
            out.append(c)
    return out


def _build_unix(variant, out_path):
    isa = {"generic": [], "avx2": ["-mavx2"], "avx512": ["-mavx512f", "-mf16c", "-mfma"]}[variant]
    if not X86 and variant != "generic":
        return False, "x86-64 only"
    flags = ["-O3", "-ffp-contract=off", "-pthread", "-DMC_VARIANT_NAME=" + variant] + isa
    errors = []
    for cc in _unix_compilers():
        cmd = cc.split() + flags + ["-o", out_path, SOURCE, "-lm"]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            return True, ""
        errors.append("%s: %s" % (" ".join(cmd), (r.stderr or "").strip()[-600:]))
    return False, "\n".join(errors) or "no C compiler found"


def _build_windows(variant, out_path):
    cl = shutil.which("cl") or shutil.which("clang-cl")
    if not cl:
        return False, "cl.exe was not found (run from a Visual Studio developer prompt)"
    if not X86 and variant != "generic":
        return False, "x86-64 only"
    clang = "clang-cl" in cl.lower()
    isa = {"generic": [],
           "avx2": ["-mavx2"] if clang else ["/arch:AVX2"],
           "avx512": ["-mavx512f", "-mf16c", "-mfma"] if clang else ["/arch:AVX512"]}[variant]
    work = tempfile.mkdtemp(prefix="mcrt")
    try:
        cmd = [cl, "/nologo", "/O2", "/MT", "/fp:precise", "/DMC_VARIANT_NAME=" + variant] + isa + ["/Fo" + work + os.sep, "/Fe" + out_path, SOURCE]
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=work)
        if r.returncode == 0 and os.path.isfile(out_path):
            return True, ""
        return False, (r.stdout + r.stderr).strip()[-1500:]
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _probe(path):
    try:
        r = subprocess.run([path, "--probe"], capture_output=True, text=True, timeout=60)
        return r.returncode == 0 and "cr4gen-probe ok" in r.stdout
    except Exception:
        return False


def build(bin_dir):
    """Compile every variant that can be built on this machine into bin_dir. The generic one must build and run."""
    os.makedirs(bin_dir, exist_ok=True)
    exe = ".exe" if sys.platform == "win32" else ""
    manifest = {"platform": sys.platform, "machine": platform.machine(), "variants": []}
    for variant in ORDER:
        out = os.path.join(bin_dir, "cr4gen-%s%s" % (variant, exe))
        ok, err = (_build_windows if sys.platform == "win32" else _build_unix)(variant, out)
        if not ok:
            if variant == "generic":
                raise SystemExit("[build_runtime] could not build the generic runtime:\n" + err)
            log("skipping %s: %s" % (variant, err.splitlines()[0][:300] if err else "not buildable here"))
            continue
        if sys.platform != "win32":
            os.chmod(out, 0o755)
        works = _probe(out)
        if variant == "generic" and not works:
            raise SystemExit("[build_runtime] the generic runtime built but failed its own --probe")
        log("built %s (%d bytes, runs on this machine: %s)" % (variant, os.path.getsize(out), works))
        manifest["variants"].append({"name": variant, "file": os.path.basename(out), "requires": REQUIRES[variant]})
    with open(os.path.join(bin_dir, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=1)
    return manifest


if __name__ == "__main__":
    dest = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "build-runtime-bin")
    print(json.dumps(build(dest), indent=1))
