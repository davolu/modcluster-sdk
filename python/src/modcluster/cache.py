"""Weight resolution: local override paths, the on-disk cache, then Hugging Face downloads."""
from __future__ import annotations

import os
import shutil
import tempfile
import urllib.request
from typing import Any, Dict, List, Optional

from .errors import ModelNotAvailableError

DEFAULT_CACHE_DIR = "~/.cache/modcluster"


class WeightCache:
    def __init__(self, cache_dir: Optional[str] = None, offline: bool = False):
        self.cache_dir = os.path.abspath(os.path.expanduser(cache_dir or os.environ.get("MODCLUSTER_CACHE") or DEFAULT_CACHE_DIR))
        self.offline = offline or os.environ.get("MODCLUSTER_OFFLINE", "") in ("1", "true", "yes")

    def model_dir(self, spec: Dict[str, Any]) -> str:
        return os.path.join(self.cache_dir, spec["suite"], spec["name"])

    def _from_local(self, spec: Dict[str, Any], local_path: Optional[str]) -> Optional[List[str]]:
        files = spec.get("files") or []
        if local_path:
            p = os.path.abspath(os.path.expanduser(local_path))
            if os.path.isfile(p):
                return [p]
            if os.path.isdir(p):
                found = [os.path.join(p, f) for f in files]
                if files and all(os.path.isfile(f) for f in found):
                    return found
                raise ModelNotAvailableError("Local path %s for %s does not contain %s" % (p, spec["id"], ", ".join(files) or "any listed file"))
            raise ModelNotAvailableError("Local path %s for %s does not exist" % (p, spec["id"]))
        root = os.environ.get("MODCLUSTER_LOCAL_MODELS")
        if root and files:
            for base in (os.path.join(root, spec["suite"], spec["name"]), os.path.join(root, spec["suite"]), root):
                found = [os.path.join(base, f) for f in files]
                if all(os.path.isfile(f) for f in found):
                    return found
        return None

    def cached(self, spec: Dict[str, Any]) -> Optional[List[str]]:
        files = spec.get("files") or []
        if not files:
            return None
        found = [os.path.join(self.model_dir(spec), f) for f in files]
        return found if all(os.path.isfile(f) for f in found) else None

    def resolve(self, spec: Dict[str, Any], local_path: Optional[str] = None) -> List[str]:
        """Return local file paths for a model's weights, downloading them on first use."""
        hit = self._from_local(spec, local_path) or self.cached(spec)
        if hit:
            return hit
        status = spec.get("status")
        hf = spec.get("hf") or {}
        if status != "ready" or not hf.get("repo"):
            raise ModelNotAvailableError(
                "%s is %s: %s Its weights are not published yet. If you have them, pass "
                "local_paths={%r: '/path/to/file'} or set MODCLUSTER_LOCAL_MODELS." % (spec["id"], status, spec.get("notes", ""), spec["id"]))
        if self.offline:
            raise ModelNotAvailableError("%s is not in the cache (%s) and offline=True" % (spec["id"], self.model_dir(spec)))
        return [self._download(spec, hf, f) for f in spec["files"]]

    def _download(self, spec: Dict[str, Any], hf: Dict[str, Any], filename: str) -> str:
        dest_dir = self.model_dir(spec)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, filename)
        remote = (hf.get("path_prefix", "").strip("/") + "/" + filename).lstrip("/")
        revision = hf.get("revision", "main")
        try:
            from huggingface_hub import hf_hub_download  # type: ignore
        except ImportError:
            hf_hub_download = None
        if hf_hub_download is not None:
            src = hf_hub_download(repo_id=hf["repo"], filename=remote, revision=revision)
            shutil.copyfile(src, dest)
            return dest
        url = "https://huggingface.co/%s/resolve/%s/%s" % (hf["repo"], revision, remote)
        req = urllib.request.Request(url, headers={"User-Agent": "modcluster-sdk/0.1.0"})
        token = os.environ.get("HF_TOKEN")
        if token:
            req.add_header("Authorization", "Bearer " + token)
        fd, tmp = tempfile.mkstemp(dir=dest_dir, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out, urllib.request.urlopen(req, timeout=120) as resp:
                shutil.copyfileobj(resp, out)
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return dest

    def clear(self, spec: Optional[Dict[str, Any]] = None) -> None:
        target = self.model_dir(spec) if spec else self.cache_dir
        if os.path.isdir(target):
            shutil.rmtree(target)
