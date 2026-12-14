"""Weight resolution: local paths, the on-disk cache, then the public Hugging Face repos (no API key)."""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from ._version import USER_AGENT
from .api import request_download
from .auth import resolve_base_url
from .errors import ModClusterAPIError, ModelNotAvailableError

DEFAULT_CACHE_DIR = "~/.cache/modcluster"



def hosted_only_error(spec: Dict[str, Any]) -> ModelNotAvailableError:
    """The error for a model that cannot run locally: not published, or published without a local runtime in this SDK."""
    model_id = spec["id"]
    if spec.get("status") == "in-progress":
        return ModelNotAvailableError("%s is still in training (status in-progress) and is not runnable yet." % model_id)
    hint = ("Set MODCLUSTER_API_KEY (get one free at modcluster.com/dashboard), for example "
            "os.environ[\"MODCLUSTER_API_KEY\"] = \"mc_live_...\" or ModCluster(api_key=\"mc_live_...\"). "
            "To run it offline with weights you already have, pass local_paths={%r: '/path/to/file'} "
            "or set MODCLUSTER_LOCAL_MODELS." % model_id)
    repo = (spec.get("hf") or {}).get("repo")
    if spec.get("status") == "ready" and repo:
        return ModelNotAvailableError(
            "%s has public Apache-2.0 weights at https://huggingface.co/%s (get them with: modcluster pull %s), but this SDK "
            "version has no local runtime for those files yet, so it runs on the hosted API. %s" % (model_id, repo, model_id, hint))
    return ModelNotAvailableError("%s has no public weights yet, so it runs on the hosted API. %s" % (model_id, hint))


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

    def available(self, spec: Dict[str, Any], local_path: Optional[str] = None) -> bool:
        """True when weights are already on disk. An explicit local_path that is missing raises."""
        if local_path:
            return self._from_local(spec, local_path) is not None
        return self._from_local(spec, None) is not None or self.cached(spec) is not None

    def resolve(self, spec: Dict[str, Any], local_path: Optional[str] = None, *, api_key: Optional[str] = None,
                base_url: Optional[str] = None, authenticated: bool = False) -> List[str]:
        """Return local file paths for a model's weights, downloading them on first use.

        The weights are public on Hugging Face (Apache-2.0), so no API key is needed. The signed API download is
        only a fallback for a model that has no public Hugging Face location in the registry.
        """
        hit = self._from_local(spec, local_path) or self.cached(spec)
        if hit:
            return hit
        hf = spec.get("hf") or {}
        if spec.get("status") == "ready" and hf.get("repo") and spec.get("files"):
            if self.offline:
                raise ModelNotAvailableError("%s is not in the cache (%s) and offline=True" % (spec["id"], self.model_dir(spec)))
            return [self._download(spec, hf, f) for f in spec["files"]]
        if authenticated and api_key:
            if self.offline:
                raise ModelNotAvailableError("%s is not in the cache (%s) and offline=True" % (spec["id"], self.model_dir(spec)))
            return self._download_from_api(spec, api_key, base_url or resolve_base_url(None))
        raise hosted_only_error(spec)

    def _download_from_api(self, spec: Dict[str, Any], api_key: str, base_url: str) -> List[str]:
        payload = request_download(base_url, api_key, spec["id"])
        files = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(files, list) or not files:
            raise ModClusterAPIError("download response for %s contained no files" % spec["id"])
        dest_dir = self.model_dir(spec)
        os.makedirs(dest_dir, exist_ok=True)
        paths: List[str] = []
        for item in files:
            if not isinstance(item, dict) or not item.get("filename") or not item.get("url"):
                raise ModClusterAPIError("download response for %s has an invalid file entry" % spec["id"])
            filename = _safe_filename(str(item["filename"]))
            dest = os.path.join(dest_dir, filename)
            sha = item.get("sha256")
            if not (isinstance(sha, str) and sha.strip()):
                sha = (spec.get("sha256") or {}).get(filename)
            self._download_url(str(item["url"]), dest, sha if isinstance(sha, str) and sha.strip() else None, dest_dir)
            paths.append(dest)
        return paths

    def _download_url(self, url: str, dest: str, sha256: Optional[str], dest_dir: str) -> None:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        fd, tmp = tempfile.mkstemp(dir=dest_dir, suffix=".part")
        try:
            try:
                with os.fdopen(fd, "wb") as out:
                    fd = -1
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        shutil.copyfileobj(resp, out)
            except urllib.error.HTTPError as e:
                raise ModClusterAPIError("download of %s failed with HTTP %s" % (os.path.basename(dest), e.code), status_code=e.code) from None
            except urllib.error.URLError as e:
                raise ModClusterAPIError("download of %s failed: %s" % (os.path.basename(dest), e.reason)) from None
            if sha256:
                _verify_sha256(tmp, sha256, os.path.basename(dest))
            os.replace(tmp, dest)
        finally:
            if fd >= 0:
                os.close(fd)
            if os.path.exists(tmp):
                os.remove(tmp)

    @staticmethod
    def hf_location(hf: Dict[str, Any], filename: str) -> Dict[str, str]:
        """Repo, path and revision of one weight file. hf["files"][filename] overrides the repo-level defaults."""
        entry = (hf.get("files") or {}).get(filename) or {}
        path = entry.get("path") or (hf.get("path_prefix", "").strip("/") + "/" + filename).lstrip("/")
        return {
            "repo": entry.get("repo") or hf["repo"],
            "path": path,
            "revision": entry.get("revision") or hf.get("revision", "main"),
        }

    def _download(self, spec: Dict[str, Any], hf: Dict[str, Any], filename: str) -> str:
        dest_dir = self.model_dir(spec)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, _safe_filename(filename))
        where = self.hf_location(hf, filename)
        endpoint = (os.environ.get("MODCLUSTER_HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
        url = "%s/%s/resolve/%s/%s" % (endpoint, where["repo"], where["revision"], where["path"])
        # Public Apache-2.0 weights: no token and no API key are sent.
        self._download_url(url, dest, (spec.get("sha256") or {}).get(filename), dest_dir)
        return dest

    def clear(self, spec: Optional[Dict[str, Any]] = None) -> None:
        target = self.model_dir(spec) if spec else self.cache_dir
        if os.path.isdir(target):
            shutil.rmtree(target)


def _safe_filename(filename: str) -> str:
    name = filename.replace("\\", "/").split("/")[-1]
    if not filename or name != filename or name in (".", ".."):
        raise ModClusterAPIError("refusing unsafe filename %r" % filename)
    return name


def _verify_sha256(path: str, expected: str, label: str) -> None:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    got = digest.hexdigest()
    if got.lower() != expected.strip().lower():
        raise ModClusterAPIError("sha256 mismatch for %s: expected %s, got %s" % (label, expected, got))
