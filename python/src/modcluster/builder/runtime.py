"""The native cr4gen runtime for the builder's int4 Mamba + Copy-Head specialists.

The C source ships with the SDK (runtime/cr4gen.c) and is compiled once per machine into the cache
(<cache>/nextjs/_runtime/). It uses AVX-512 when the CPU has it and plain C otherwise, with OpenMP when the
compiler supports it. Set MODCLUSTER_CR4GEN to use a binary you built yourself."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

from .errors import BuildError

SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runtime", "cr4gen.c")


def _compilers() -> List[str]:
    out = []
    for c in (os.environ.get("CC"), "cc", "gcc", "clang"):
        if c and shutil.which(c) and c not in out:
            out.append(c)
    return out


def ensure_runtime(cache_dir: str) -> Tuple[str, bool]:
    """Return (path to the cr4gen binary, True if it was compiled now)."""
    override = os.environ.get("MODCLUSTER_CR4GEN")
    if override:
        if not os.path.isfile(override):
            raise BuildError("MODCLUSTER_CR4GEN points at %s, which does not exist" % override)
        return override, False
    with open(SOURCE, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()[:12]
    out_dir = os.path.join(cache_dir, "nextjs", "_runtime")
    exe = os.path.join(out_dir, "cr4gen-%s%s" % (digest, ".exe" if sys.platform == "win32" else ""))
    if os.path.isfile(exe):
        return exe, False
    compilers = _compilers()
    if not compilers:
        raise BuildError("The App Builder compiles a small C runtime once and needs a C compiler (gcc or clang). "
                         "Install one (Ubuntu: sudo apt install build-essential, macOS: xcode-select --install) "
                         "or set MODCLUSTER_CR4GEN to a prebuilt cr4gen binary.")
    os.makedirs(out_dir, exist_ok=True)
    flag_sets = [["-O3", "-march=native", "-fopenmp"], ["-O3", "-mcpu=native", "-fopenmp"], ["-O3", "-march=native"],
                 ["-O3", "-mcpu=native"], ["-O3", "-fopenmp"], ["-O3"]]
    errors = []
    for cc in compilers:
        for flags in flag_sets:
            fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
            os.close(fd)
            r = subprocess.run([cc] + flags + ["-o", tmp, SOURCE, "-lm"], capture_output=True, text=True)
            if r.returncode == 0:
                os.chmod(tmp, 0o755)
                os.replace(tmp, exe)
                return exe, True
            os.remove(tmp)
            errors.append("%s %s: %s" % (cc, " ".join(flags), (r.stderr or "").strip().splitlines()[-1:] or ""))
    raise BuildError("Could not compile the cr4gen runtime. Last errors:\n" + "\n".join(str(e) for e in errors[-3:]))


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
