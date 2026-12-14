"""The native cr4gen runtime for the builder's int4 Mamba + Copy-Head specialists.

Normal installs need no C compiler: the platform wheels bundle the precompiled runtime in `runtime/bin/` (portable
`generic`, plus `avx2` and `avx512` fast variants on x86-64). The best variant the CPU can run is picked at first use.
Only on an unusual platform with no bundled binary does the SDK compile the C source (runtime/cr4gen.c) once into
<cache>/nextjs/_runtime/, which needs gcc or clang. Set MODCLUSTER_CR4GEN to use a binary you built yourself, and
MODCLUSTER_CR4GEN_VARIANT=generic|avx2|avx512 to force a bundled variant."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from .errors import BuildError

SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime", "cr4gen.c")
BIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime", "bin")

# Where the runtime that ensure_runtime() returned came from: {"source": "env"|"bundled"|"cache"|"compiled", "variant": ...}
LAST: Dict[str, Any] = {}
_PROBES: Dict[Tuple[str, int, int], bool] = {}


def _compilers() -> List[str]:
    out = []
    for c in (os.environ.get("CC"), "cc", "gcc", "clang"):
        if c and shutil.which(c.split()[0]) and c not in out:
            out.append(c)
    return out


def cpu_flags() -> Optional[Set[str]]:
    """The x86 CPU features that matter here (lower case), or None when they can't be read (then only --probe decides)."""
    try:
        if sys.platform.startswith("linux"):
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("flags"):
                        return set(line.split(":", 1)[1].split())
            return None
        if sys.platform == "darwin":
            out = ""
            for key in ("machdep.cpu.features", "machdep.cpu.leaf7_features"):
                r = subprocess.run(["sysctl", "-n", key], capture_output=True, text=True, timeout=10)
                out += " " + r.stdout
            flags = set(out.lower().split())
            return {"avx512f" if f == "avx512f" else f for f in flags} | ({"f16c"} if "f16c" in flags else set())
        if sys.platform == "win32":
            import ctypes

            present = ctypes.windll.kernel32.IsProcessorFeaturePresent  # type: ignore[attr-defined]
            flags = set()
            if present(40):
                flags.add("avx2")
            if present(41):
                flags |= {"avx512f", "f16c", "avx2"}
            return flags
    except Exception:
        return None
    return None


def _probe(path: str) -> bool:
    """Run `<binary> --probe`: True only when the variant starts and runs its own vector instructions on this CPU."""
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
        if key not in _PROBES:
            r = subprocess.run([path, "--probe"], capture_output=True, text=True, timeout=60)
            _PROBES[key] = r.returncode == 0 and "cr4gen-probe ok" in r.stdout
        return _PROBES[key]
    except (OSError, subprocess.SubprocessError):
        return False


def _is_x86() -> bool:
    return platform.machine().lower() in ("x86_64", "amd64", "x64", "i686", "i386")


def bundled_variants() -> List[Dict[str, Any]]:
    """The variants shipped inside this install, fastest first (empty for the pure-Python sdist or an editable checkout)."""
    try:
        with open(os.path.join(BIN_DIR, "manifest.json")) as f:
            vs = json.load(f).get("variants", [])
    except (OSError, ValueError):
        return []
    return [v for v in vs if os.path.isfile(os.path.join(BIN_DIR, v.get("file", "")))]


def _runnable(path: str, cache_dir: str, variant: str) -> str:
    """Make sure the bundled binary is executable (zip extractors can drop the bit); copy it into the cache if the install is read-only."""
    if os.access(path, os.X_OK):
        return path
    try:
        os.chmod(path, 0o755)
        if os.access(path, os.X_OK):
            return path
    except OSError:
        pass
    out_dir = os.path.join(cache_dir, "nextjs", "_runtime")
    os.makedirs(out_dir, exist_ok=True)
    dst = os.path.join(out_dir, "bundled-" + os.path.basename(path))
    shutil.copy2(path, dst)
    os.chmod(dst, 0o755)
    return dst


def find_bundled(cache_dir: str) -> Optional[Tuple[str, str]]:
    """(path, variant) of the fastest bundled variant this CPU can run, or None when nothing bundled fits."""
    if os.environ.get("MODCLUSTER_CR4GEN_NO_BUNDLED"):
        return None
    variants = bundled_variants()
    forced = os.environ.get("MODCLUSTER_CR4GEN_VARIANT")
    if forced:
        match = [v for v in variants if v["name"] == forced]
        if not match:
            raise BuildError("MODCLUSTER_CR4GEN_VARIANT=%s, but this install only bundles: %s" % (forced, ", ".join(v["name"] for v in variants) or "nothing"))
        variants = match
    flags = cpu_flags() if _is_x86() else None
    for v in variants:
        needs = v.get("requires") or []
        if needs and flags is not None and not set(needs) <= flags:
            continue
        path = os.path.join(BIN_DIR, v["file"])
        if _probe(path):
            return _runnable(path, cache_dir, v["name"]), v["name"]
    return None


def ensure_runtime(cache_dir: str) -> Tuple[str, bool]:
    """Return (path to the cr4gen binary, True if it was compiled now).

    Order: MODCLUSTER_CR4GEN, then the binary bundled in the wheel, then a copy compiled earlier into the cache, and only
    then a compile from source (needs gcc or clang; unusual platforms only)."""
    override = os.environ.get("MODCLUSTER_CR4GEN")
    if override:
        if not os.path.isfile(override):
            raise BuildError("MODCLUSTER_CR4GEN points at %s, which does not exist" % override)
        LAST.clear()
        LAST.update(source="env", variant="custom")
        return override, False
    bundled = find_bundled(cache_dir)
    if bundled:
        LAST.clear()
        LAST.update(source="bundled", variant=bundled[1])
        return bundled[0], False
    with open(SOURCE, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:12]
    out_dir = os.path.join(cache_dir, "nextjs", "_runtime")
    exe = os.path.join(out_dir, "cr4gen-%s%s" % (digest, ".exe" if sys.platform == "win32" else ""))
    if os.path.isfile(exe):
        LAST.clear()
        LAST.update(source="cache", variant="native")
        return exe, False
    compilers = _compilers()
    if not compilers:
        raise BuildError(
            "No prebuilt App Builder runtime fits this platform (%s, %s), so it has to be compiled once from source, and no C compiler "
            "(gcc or clang) was found. Install one (Debian/Ubuntu: sudo apt install build-essential, macOS: xcode-select --install) "
            "or set MODCLUSTER_CR4GEN to a cr4gen binary. Regular Linux, macOS and Windows installs from pip include the prebuilt runtime, "
            "so if you see this on one of those, upgrade pip and reinstall: pip install -U --force-reinstall modcluster."
            % (platform.system() or sys.platform, platform.machine() or "unknown"))
    os.makedirs(out_dir, exist_ok=True)
    flag_sets = [["-O3", "-march=native", "-pthread"], ["-O3", "-mcpu=native", "-pthread"], ["-O3", "-pthread"], ["-O3"]]
    errors = []
    for cc in compilers:
        for flags in flag_sets:
            fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
            os.close(fd)
            r = subprocess.run(cc.split() + flags + ["-o", tmp, SOURCE, "-lm"], capture_output=True, text=True)
            if r.returncode == 0:
                os.chmod(tmp, 0o755)
                os.replace(tmp, exe)
                LAST.clear()
                LAST.update(source="compiled", variant="native")
                return exe, True
            os.remove(tmp)
            errors.append("%s %s: %s" % (cc, " ".join(flags), (r.stderr or "").strip().splitlines()[-1:] or ""))
    raise BuildError("Could not compile the cr4gen runtime from source. Last errors:\n" + "\n".join(str(e) for e in errors[-3:]))


def load_tokenizer(path: str) -> Any:
    try:
        from tokenizers import Tokenizer  # type: ignore
    except ImportError:
        raise BuildError('The App Builder needs the tokenizers package: pip install "modcluster[builder]"') from None
    return Tokenizer.from_file(path)


class Specialist:
    """One resident specialist: a cr4gen process that exits on close(), so only one model is in memory at a time."""

    def __init__(self, model_id: str, runtime: str, model_path: str, ident_path: str, tokenizer: Any, threads: int):
        self.model_id = model_id
        self.tok = tokenizer
        self.t0 = time.time()
        env = dict(os.environ, OMP_WAIT_POLICY="PASSIVE")
        self.p = subprocess.Popen([runtime, model_path, ident_path, str(threads)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, bufsize=1, env=env)
        line = self.p.stderr.readline() if self.p.stderr else ""
        try:
            self.info = json.loads(line)
        except ValueError:
            rest = self.p.stderr.read() if self.p.stderr else ""
            raise BuildError("cr4gen failed to load %s: %s" % (model_id, (line + rest).strip()[:500])) from None
        self.stats: Dict[str, Any] = {"calls": 0, "gen_tokens": 0, "prompt_tokens": 0, "prefill_s": 0.0, "decode_s": 0.0}

    def gen(self, text: str, max_new: int) -> Tuple[str, bool]:
        ids = self.tok.encode(text).ids
        assert self.p.stdin and self.p.stdout
        self.p.stdin.write("G %d %d %s\n" % (max_new, len(ids), " ".join(map(str, ids))))
        self.p.stdin.flush()
        parts = self.p.stdout.readline().split()
        if not parts or parts[0] != "O":
            raise BuildError("cr4gen returned an unexpected reply for %s" % self.model_id)
        k = int(parts[1])
        out = [int(x) for x in parts[2:2 + k]]
        s = self.stats
        s["calls"] += 1
        s["gen_tokens"] += k
        s["prompt_tokens"] += len(ids)
        s["prefill_s"] += float(parts[2 + k])
        s["decode_s"] += float(parts[3 + k])
        return self.tok.decode([t for t in out if t != 0]), bool(out) and out[-1] == 0

    def close(self) -> Dict[str, Any]:
        rss = None
        try:
            assert self.p.stdin
            self.p.stdin.write("Q\n")
            self.p.stdin.flush()
            self.p.wait(timeout=60)
            m = re.search(r'"peak_rss_MB": ([0-9.]+)', self.p.stderr.read() if self.p.stderr else "")
            rss = float(m.group(1)) if m else None
        except Exception:
            self.p.kill()
        s = self.stats
        return dict(s, model=self.model_id, load_s=self.info.get("load_s"), peak_rss_MB=rss,
                    decode_tok_per_s=round(s["gen_tokens"] / s["decode_s"], 1) if s["decode_s"] else None,
                    wall_s=round(time.time() - self.t0, 2))
