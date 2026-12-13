"""Bridge to the native 4-bit .cr4 / .cr4g CPU runtime.

The runtime is a separate native executable (C + SIMD) speaking a line protocol on stdin/stdout:
    G <max_new> <n> <id_1> ... <id_n>   ->   O <k> <ids...> <prefill_s> <decode_s>
    Q                                    ->   exit
Point MODCLUSTER_CR4_RUNTIME at the executable (a command line is allowed). The model path, any extra
files listed in the model's config "runtime_files", and the thread count are passed as arguments.
"""
from __future__ import annotations

import os
import shlex
import subprocess
import threading
from typing import Any, Dict, List, Optional

from .._core import read_cr4_header
from ..errors import BackendUnavailableError
from .base import Backend


class Cr4Backend(Backend):
    name = "cr4"

    def __init__(self, spec: Dict[str, Any], paths: List[str], threads: Optional[int] = None):
        super().__init__(spec, paths, threads)
        self.model_path = next(p for p in paths if p.endswith((".cr4", ".cr4g")))
        self.header = read_cr4_header(self.model_path)
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self.tokenizer = None
        tok = next((p for p in paths if p.endswith("tokenizer.json")), None)
        if tok:
            try:
                from tokenizers import Tokenizer

                self.tokenizer = Tokenizer.from_file(tok)
            except ImportError:
                self.tokenizer = None

    def _start(self) -> subprocess.Popen:
        cmd = os.environ.get("MODCLUSTER_CR4_RUNTIME") or self.config.get("runtime")
        if not cmd:
            raise BackendUnavailableError(
                "%s needs the native cr4 runtime: set MODCLUSTER_CR4_RUNTIME to its executable" % self.spec["id"])
        extra = [os.path.join(os.path.dirname(self.model_path), f) for f in self.config.get("runtime_files", [])]
        argv = shlex.split(cmd) + [self.model_path] + extra + [str(self.threads)]
        return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)

    def run(self, input_data: Any, max_new_tokens: int = 128, **kwargs: Any) -> Any:
        if isinstance(input_data, str):
            if self.tokenizer is None:
                raise BackendUnavailableError("%s needs tokenizer.json and pip install 'modcluster[tokenizers]' for text input; or pass token ids" % self.spec["id"])
            ids = self.tokenizer.encode(input_data).ids
        else:
            ids = [int(x) for x in input_data]
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._proc = self._start()
            assert self._proc.stdin and self._proc.stdout
            self._proc.stdin.write("G %d %d %s\n" % (max_new_tokens, len(ids), " ".join(map(str, ids))))
            self._proc.stdin.flush()
            line = self._proc.stdout.readline().split()
        if not line or line[0] != "O":
            raise RuntimeError("cr4 runtime returned an unexpected reply: %r" % " ".join(line))
        k = int(line[1])
        out_ids = [int(x) for x in line[2:2 + k]]
        result: Dict[str, Any] = {"ids": out_ids, "prefill_s": float(line[2 + k]), "decode_s": float(line[3 + k])}
        if self.tokenizer is not None:
            result["text"] = self.tokenizer.decode(out_ids)
        return result

    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                try:
                    assert self._proc.stdin
                    self._proc.stdin.write("Q\n")
                    self._proc.stdin.flush()
                    self._proc.wait(timeout=5)
                except Exception:
                    self._proc.kill()
            self._proc = None
