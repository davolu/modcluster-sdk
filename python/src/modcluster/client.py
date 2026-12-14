"""The ModCluster client: lazy loading, a thread-safe LRU memory budget, run / run_many / pipeline."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Sequence

from ._json import to_jsonable
from .api import hosted_run
from .auth import resolve_api_key, resolve_base_url
from .backends import BACKENDS, MODEL_BACKENDS, Backend, CallableBackend
from .cache import DEFAULT_CACHE_DIR, WeightCache, hosted_only_error
from .errors import AuthenticationError, MemoryBudgetError, UnknownModelError
from .registry import Registry

MODES = ("auto", "hosted", "local")

StopIf = Callable[[str, Any], bool]
_MB = 1024 * 1024


class Pipeline:
    """Runs models in order; each model's output feeds the next one.

    The next input is output["text"] when a step returns a dict with a text field, the output itself
    when a step returns a string, and otherwise the previous input (so classifiers act as gates).
    stop_if(step_model_id, output) returning True ends the pipeline early.
    """

    def __init__(self, client: "ModCluster", model_ids: Sequence[str], stop_if: Optional[StopIf] = None):
        if not model_ids:
            raise ValueError("a pipeline needs at least one model id")
        self.client = client
        self.model_ids = list(model_ids)
        self.stop_if = stop_if
        for mid in self.model_ids:
            client.info(mid)  # fail fast on unknown ids

    def __call__(self, input_data: Any, **kwargs: Any) -> Dict[str, Any]:
        steps: List[Dict[str, Any]] = []
        current = input_data
        output: Any = None
        stopped_at: Optional[str] = None
        for mid in self.model_ids:
            t0 = time.perf_counter()
            output = self.client.run(mid, current, **kwargs)
            steps.append({"model": mid, "output": output, "ms": round((time.perf_counter() - t0) * 1000, 3)})
            if self.stop_if is not None and self.stop_if(mid, output):
                stopped_at = mid
                break
            if isinstance(output, dict) and isinstance(output.get("text"), str):
                current = output["text"]
            elif isinstance(output, str):
                current = output
        return {"output": output, "steps": steps, "stopped_early": stopped_at is not None, "stopped_at": stopped_at}


class _Loaded:
    __slots__ = ("backend", "bytes")

    def __init__(self, backend: Backend, nbytes: int):
        self.backend = backend
        self.bytes = nbytes


class ModCluster:
    """Run ModCluster specialist models on the hosted API or locally on CPU.

    mode="auto" (default) uses weights already on disk, otherwise the hosted API when an
    API key is available, otherwise a public weight download from Hugging Face. mode="hosted" always calls
    POST /api/v1/run and is the only mode that needs an API key. mode="local" always runs on CPU
    and downloads the public Apache-2.0 weights from Hugging Face on first use: no sign-in and no API key.
    """

    def __init__(self, cache_dir: Optional[str] = None, max_memory_mb: Optional[float] = None, offline: bool = False,
                 local_paths: Optional[Dict[str, str]] = None, registry: Optional[Registry] = None, threads: Optional[int] = None,
                 api_key: Optional[str] = None, base_url: Optional[str] = None, mode: str = "auto"):
        if mode not in MODES:
            raise ValueError("mode must be auto, hosted, or local, got %r" % (mode,))
        self.registry = registry or Registry.load()
        self.cache = WeightCache(cache_dir, offline)
        self.offline = self.cache.offline
        self.max_memory_mb = max_memory_mb
        self.threads = threads
        self.mode = mode
        self._api_key = api_key
        self._base_url = base_url
        self.evictions = 0
        self._local: Dict[str, str] = dict(local_paths or {})
        self._custom: Dict[str, Dict[str, Any]] = {}
        self._loaded: "OrderedDict[str, _Loaded]" = OrderedDict()
        self._lock = threading.RLock()
        self._load_locks: Dict[str, threading.Lock] = {}

    def _resolved_api_key(self) -> Optional[str]:
        if self._api_key is not None:
            return self._api_key.strip() or None
        return resolve_api_key(None)

    def _resolved_base_url(self) -> str:
        return resolve_base_url(self._base_url)

    # catalog
    def list_models(self, suite: Optional[str] = None, status: Optional[str] = None) -> List[Dict[str, Any]]:
        models = self.registry.list(suite=suite, status=status)
        for mid, c in sorted(self._custom.items()):
            spec = c["spec"]
            if (not suite or spec["suite"] == suite) and (not status or spec["status"] == status):
                models.append(dict(spec))
        return models

    def info(self, model_id: str) -> Dict[str, Any]:
        if model_id in self._custom:
            return dict(self._custom[model_id]["spec"])
        spec = self.registry.get(model_id)
        spec["cached"] = self.cache.cached(spec) is not None
        spec["loaded"] = model_id in self._loaded
        return spec

    def register(self, model_id: str, fn: Callable[..., Any], size_mb: float = 0.0, **meta: Any) -> None:
        """Register a custom in-process model (a Python callable) under a suite/model-name id."""
        if "/" not in model_id:
            raise ValueError("model ids look like suite/model-name")
        spec = {"id": model_id, "suite": model_id.split("/")[0], "name": model_id.split("/")[1], "backend": "custom",
                "status": "ready", "size_mb": size_mb, "files": [], "config": {}, "hf": None}
        spec.update(meta)
        with self._lock:
            self.unload(model_id)
            self._custom[model_id] = {"fn": fn, "spec": spec, "bytes": int(size_mb * _MB)}

    def set_local_path(self, model_id: str, path: str) -> None:
        self.info(model_id)
        self._local[model_id] = path

    def pull(self, model_id: str) -> List[str]:
        """Make sure the weights are on disk and return their paths.

        Public weights come from Hugging Face (Apache-2.0) with no API key. Only a model with no public
        weights yet is fetched with an API key, through POST /api/v1/models/download.
        """
        if model_id in self._custom:
            return []
        key = self._resolved_api_key()
        return self.cache.resolve(self.registry.get(model_id), self._local.get(model_id),
                                  api_key=key, base_url=self._resolved_base_url(), authenticated=bool(key))

    def build_app(self, prompt: str, out_dir: str, on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
                  **kwargs: Any) -> Dict[str, Any]:
        """Build a Next.js + Prisma + SQLite app from a plain-English prompt into out_dir, on this machine.

        Downloads the 9 nextjs/* builder models into the cache on first use (sha256 checked; needs
        MODCLUSTER_API_KEY), uses the precompiled cr4gen runtime that ships in the wheel (no C compiler needed on normal installs) and npm-installs the Next.js template once, then
        runs plan -> generate -> verify (prisma, tsc, next build) with the build-fixer retry loop.
        on_event gets progress dicts: {"type", "step", "model", "status", "ms", "files", ...}.
        Extra keyword arguments: threads, max_fix (default 4), overwrite (default False).
        Returns a report dict with ok, out_dir, files, wall_s and per-step timings.
        """
        from .builder import build_app as _build_app
        return _build_app(self, prompt, out_dir, on_event, **kwargs)

    def clear_cache(self, model_id: Optional[str] = None) -> None:
        if model_id:
            self.unload(model_id)
            self.cache.clear(self.registry.get(model_id))
        else:
            self.unload_all()
            self.cache.clear()

    # memory management
    @property
    def memory_used_mb(self) -> float:
        with self._lock:
            return sum(l.bytes for l in self._loaded.values()) / _MB

    def loaded_models(self) -> List[str]:
        """Loaded model ids, least recently used first."""
        with self._lock:
            return list(self._loaded)

    def unload(self, model_id: str) -> bool:
        with self._lock:
            entry = self._loaded.pop(model_id, None)
        if entry:
            entry.backend.close()
        return entry is not None

    def unload_all(self) -> None:
        for mid in self.loaded_models():
            self.unload(mid)

    def _budget_bytes(self) -> Optional[int]:
        return None if not self.max_memory_mb else int(self.max_memory_mb * _MB)

    def _make_room(self, incoming: int, model_id: str) -> None:
        budget = self._budget_bytes()
        if budget is None:
            return
        if incoming > budget:
            raise MemoryBudgetError("%s needs %.1f MB but max_memory_mb is %s" % (model_id, incoming / _MB, self.max_memory_mb))
        victims = []
        with self._lock:
            used = sum(l.bytes for l in self._loaded.values())
            while self._loaded and used + incoming > budget:
                vid, entry = self._loaded.popitem(last=False)
                used -= entry.bytes
                self.evictions += 1
                victims.append(entry)
        for v in victims:
            v.backend.close()

    def _build(self, model_id: str, mode: str) -> Backend:
        if model_id in self._custom:
            c = self._custom[model_id]
            return CallableBackend(c["spec"], c["fn"], c["bytes"])
        spec = self.registry.get(model_id)
        if self._no_local_runtime(spec, model_id):
            raise hosted_only_error(spec)
        backend_cls = MODEL_BACKENDS.get(model_id) or BACKENDS.get(spec["backend"])
        if backend_cls is None:
            raise UnknownModelError("%s uses backend %r which is not installed" % (model_id, spec["backend"]))
        key = self._resolved_api_key()
        paths = self.cache.resolve(spec, self._local.get(model_id), api_key=key, base_url=self._resolved_base_url(),
                                   authenticated=mode == "local" and bool(key))
        return backend_cls(spec, paths, self.threads)

    def load(self, model_id: str, mode: Optional[str] = None) -> Backend:
        with self._lock:
            hit = self._loaded.get(model_id)
            if hit:
                self._loaded.move_to_end(model_id)
                return hit.backend
            lock = self._load_locks.setdefault(model_id, threading.Lock())
        with lock:
            with self._lock:
                hit = self._loaded.get(model_id)
                if hit:
                    self._loaded.move_to_end(model_id)
                    return hit.backend
            backend = self._build(model_id, mode or self.mode)
            nbytes = int(backend.memory_bytes)
            try:
                self._make_room(nbytes, model_id)
            except MemoryBudgetError:
                backend.close()
                raise
            with self._lock:
                self._loaded[model_id] = _Loaded(backend, nbytes)
            return backend

    def _no_local_runtime(self, spec: Dict[str, Any], model_id: str) -> bool:
        """True when the published weights have no local runtime in this SDK and the caller gave no weights of their own."""
        if spec.get("local_runtime") is not False:
            return False
        return self.cache._from_local(spec, self._local.get(model_id)) is None

    def _route(self, model_id: str, mode: str) -> str:
        """Return 'hosted' or 'local' for this call."""
        if model_id in self._custom:
            return "local"
        if mode == "hosted":
            return "hosted"
        if mode == "local":
            return "local"
        spec = self.registry.get(model_id)
        if self._no_local_runtime(spec, model_id):
            if self._resolved_api_key():
                return "hosted"
            raise hosted_only_error(spec)
        if self.cache.available(spec, self._local.get(model_id)):
            return "local"
        if self._resolved_api_key():
            return "hosted"
        if spec.get("status") != "ready":
            raise hosted_only_error(spec)
        return "local"

    def _hosted(self, model_id: str, input_data: Any, options: Dict[str, Any]) -> Any:
        key = self._resolved_api_key()
        if not key:
            raise AuthenticationError(
                "hosted mode needs an API key. Set MODCLUSTER_API_KEY, pass api_key=..., "
                "or run 'modcluster login'. Get a key at https://modcluster.com/dashboard."
            )
        return hosted_run(self._resolved_base_url(), key, model_id, input_data, options)

    # inference
    def run(self, model_id: str, input_data: Any, **kwargs: Any) -> Any:
        mode = kwargs.pop("mode", None) or self.mode
        if mode not in MODES:
            raise ValueError("mode must be auto, hosted, or local, got %r" % (mode,))
        if self._route(model_id, mode) == "hosted":
            return self._hosted(model_id, input_data, kwargs)
        return to_jsonable(self.load(model_id, mode).run(input_data, **kwargs))

    def run_many(self, model_ids: Sequence[str], input_data: Any, max_workers: Optional[int] = None, **kwargs: Any) -> Dict[str, Any]:
        """Run several models on the same input in parallel threads; returns {model_id: output}."""
        ids = list(dict.fromkeys(model_ids))
        for mid in ids:
            self.info(mid)
        if not ids:
            return {}
        with ThreadPoolExecutor(max_workers=max_workers or min(8, len(ids))) as pool:
            futures = {mid: pool.submit(self.run, mid, input_data, **kwargs) for mid in ids}
            return {mid: f.result() for mid, f in futures.items()}

    def pipeline(self, model_ids: Sequence[str], stop_if: Optional[StopIf] = None, max_memory_mb: Optional[float] = None) -> Pipeline:
        """Chain models; with max_memory_mb the pipeline gets its own budget-limited client."""
        client = self
        if max_memory_mb is not None and max_memory_mb != self.max_memory_mb:
            client = self._child(max_memory_mb)
        return Pipeline(client, model_ids, stop_if)

    def _child(self, max_memory_mb: Optional[float]) -> "ModCluster":
        child = ModCluster(self.cache.cache_dir, max_memory_mb, self.offline, dict(self._local), self.registry, self.threads,
                           api_key=self._api_key, base_url=self._base_url, mode=self.mode)
        child._custom = self._custom
        return child

    def close(self) -> None:
        self.unload_all()

    def __enter__(self) -> "ModCluster":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
